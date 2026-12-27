from __future__ import annotations

import hmac
import math
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any, Callable

from .db import Database, decode, encode, utc_now, REPORT_REGION, REPORT_EVENT_SUMMARY, REPORT_EVIDENCE_SUMMARY
from .city_data import AIR_FIELDS, WEATHER_FIELDS, LOCATION, china_aqi_category, european_aqi_description, fetch_city_data, weather_description
from .city_query import summarize_city_query
from .live_services import LiveCityServices
from .investigation_model import CHECKS, choose_check
from .mock_data import COURSE_ASSETS, COURSE_ROAD_SCENARIOS, environment_samples, resource_samples
from .signal_simulation import simulate_signal


OBSERVATION_TTL = {
    "china_aqi": timedelta(hours=3),
    "european_aqi": timedelta(hours=3),
    "pm2_5": timedelta(hours=3),
    "temperature_2m": timedelta(hours=6),
    "wind_speed_10m": timedelta(hours=6),
    "congestion_index": timedelta(minutes=30),
    "traffic_slow_share": timedelta(minutes=15),
    "resource_occupancy": timedelta(minutes=60),
}

REPORT_STATUS_BY_EVENT_STATUS = {
    "PENDING_APPROVAL": "UNDER_REVIEW",
    "IN_PROGRESS": "IN_PROGRESS",
    "SIMULATED_COMPLETE": "IN_PROGRESS",
    "WAITING_FOR_DETAILS": "NEEDS_INFO",
    "NEEDS_REPAIR": "NEEDS_REPAIR",
    "RESOLVED": "RESOLVED",
    "CANCELLED": "CANCELLED",
}
REPORT_REQUESTS = {"LOCATION", "DETAIL"}

PUBLIC_ALERT_CATEGORIES = {"ENVIRONMENT", "TRAFFIC", "RESOURCE"}
LATEST_OBSERVATION_ORDER = "o2.simulated, julianday(o2.observed_at) DESC, o2.rowid DESC"
SYNC_SOURCES = (
    ("shanghai-air", "shanghai_air", ("china_aqi",), "上海 · 徐汇区"),
    ("open-meteo-air", "air", AIR_FIELDS, LOCATION),
    ("open-meteo-weather", "weather", WEATHER_FIELDS, LOCATION),
)
SYNC_SOURCE_IDS = tuple(source[0] for source in SYNC_SOURCES)
SYNC_SOURCES_SQL = "SELECT id,enabled FROM sources WHERE id IN (?,?,?)"
HISTORY_METRICS = {
    "china_aqi": ("shanghai-air", "中国 AQI"),
    "temperature_2m": ("open-meteo-weather", "气温"),
    "congestion_index": ("citysense-mock-traffic", "路况演练"),
    "traffic_slow_share": ("amap-traffic", "徐家汇通行缓慢路段占比"),
    "resource_occupancy": ("citysense-mock-resources", "公共资源演练"),
    "charger_occupancy": ("citysense-mock-resources", "充电桩演练"),
    "waste_fill": ("citysense-mock-resources", "环卫演练"),
    "lighting_power": ("citysense-mock-resources", "照明演练"),
    "noise_level": ("citysense-mock-environment", "环境噪声"),
    "water_oxygen": ("citysense-mock-environment", "河道溶解氧"),
}
MOCK_SERIES_SOURCES = {
    "citysense-mock-resources": resource_samples,
    "citysense-mock-environment": environment_samples,
}
OPEN_METRICS = {
    "temperature_2m": {
        "name": "Open-Meteo",
        "url": "https://open-meteo.com/en/docs",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "method": "按上海本地小时汇总的网格气温估算",
    },
    "congestion_index": {"name": "CitySense", "method": "按上海本地小时汇总的合成演练数据"},
    "resource_occupancy": {"name": "CitySense", "method": "按上海本地小时汇总的合成演练数据"},
    **{
        metric: {"name": "CitySense", "method": "按上海本地小时汇总的合成演练数据"}
        for metric in ("charger_occupancy", "waste_fill", "lighting_power", "noise_level", "water_oxygen")
    },
}
EVENT_QUEUE_SELECT = (
    "SELECT e.*,q.status AS investigation_queue_status,x.reason AS escalation_reason,x.assigned_to,"
    "(SELECT r.status FROM reports r WHERE r.event_id=e.id LIMIT 1) AS report_status "
    "FROM events e LEFT JOIN investigation_queue q ON q.event_id=e.id LEFT JOIN event_escalations x ON x.event_id=e.id "
)
EVENT_QUEUE_ORDER = (
    "ORDER BY CASE WHEN e.category='CITIZEN_REPORT' AND e.severity='HIGH' AND e.status NOT IN ('RESOLVED','CANCELLED') "
    "THEN 0 ELSE 1 END, CASE e.status WHEN 'PENDING_APPROVAL' THEN 0 WHEN 'OPEN' THEN 1 WHEN 'IN_PROGRESS' THEN 2 "
    "WHEN 'NEEDS_REPAIR' THEN 2 WHEN 'SIMULATED_COMPLETE' THEN 3 ELSE 4 END, e.updated_at DESC,e.detected_at DESC"
)
URGENT_REPORT_REASON = "紧急报修涉及人身安全或公共危险，请运营优先接管。"
URGENT_REPORT_TERMS = re.compile(
    r"有人.{0,3}(?:受伤|被困|昏迷|落水)|人员(?:受伤|伤亡|被困)|人身危险|危及.{0,4}人身安全|呼吸困难|大量出血|"
    r"火灾|起火|触电|燃气泄漏|煤气泄漏|道路.{0,2}坍塌|正在坍塌|紧急救援"
)
NEGATED_URGENT_TERMS = re.compile(
    r"(?:没有(?:发现|发生)?|未发现|尚无|暂无|未见|无|未发生)(?:任何|明显)?"
    r"(?:人员|有人|人)?(?:受伤|伤亡|被困|昏迷|落水|触电|火灾|起火|燃气泄漏|煤气泄漏)"
    r"|(?:没人|无人)(?:受伤|被困|昏迷|落水|触电)"
    r"|(?:不需要|无需|不用)紧急救援|(?:不涉及|不危及)人身安全"
)
INVESTIGATION_TOOLS = {
    "ENVIRONMENT": (("核对天气", ("wind_speed_10m",)), ("查询同区路况", ("traffic_slow_share", "congestion_index"))),
    "TRAFFIC": (("查询同区空气质量", ("china_aqi", "european_aqi")), ("核对天气", ("wind_speed_10m",)), ("核对同期降雨", ("rain",))),
    "RESOURCE": (("查询同区路况", ("traffic_slow_share", "congestion_index")), ("核对天气", ("wind_speed_10m",))),
}
FIELD_CHECKS = {
    "ENVIRONMENT": "复核站点或相邻区域的同期观测。若异常持续，再查现场污染源和施工记录。",
    "TRAFFIC": "核实具体受影响路段，查事故、施工和相邻路段情况。",
    "RESOURCE": "核对设施实际容量、当前使用量和可替代服务点。",
    "CITIZEN_REPORT": "到报修地点确认问题是否存在、影响范围和处理进展。",
}
CAUSE_SOURCES = {"FIELD": "现场核查", "OPERATOR_RECORD": "主管部门或设施方记录"}


def cause_hypotheses(category: str, trigger: sqlite3.Row | None, readings: dict[str, tuple[sqlite3.Row, str]]) -> list[dict]:
    """Use temporally aligned observations as leads for verification."""
    signals = {
        "ENVIRONMENT": ("wind_speed_10m", "风弱可能不利于扩散", "查同期背景站点和污染源记录。"),
        "TRAFFIC": ("rain", "降雨可能影响通行", "查受影响路段积水、事故和施工记录，核对异常起止时间。"),
    }
    if not trigger or category not in signals:
        return []
    metric, title, next_check = signals[category]
    support = readings.get(metric)
    if not support:
        return []
    reading, evidence_id = support
    if bool(trigger["simulated"]) != bool(reading["simulated"]) or trigger["source_id"] == reading["source_id"]:
        return []
    observed_times = [datetime.fromisoformat(item["observed_at"]) for item in (trigger, reading)]
    first, second = (value if value.tzinfo else value.replace(tzinfo=timezone.utc) for value in observed_times)
    interval = abs(first - second)
    if interval > timedelta(minutes=30):
        return []
    value = reading["value"]
    if (metric == "wind_speed_10m" and not 0 <= value <= 2) or (metric == "rain" and value <= 0):
        return []
    return [{
        "title": title, "evidence_id": evidence_id, "simulated": bool(reading["simulated"]),
        "limit": "同区同期的背景观测只支持把它列为待核线索。",
        "next_check": next_check,
    }]


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def plan_digest(plan: sqlite3.Row) -> str:
    fields = ("id", "event_id", "version", "title", "summary", "risk_level", "actions_json", "evidence_ids_json")
    return sha256(encode([plan[field] for field in fields]).encode("utf-8")).hexdigest()


class CitySenseService:
    def __init__(
        self, database: Database, live_fetcher: Callable[[], dict] = fetch_city_data, *, service_stub: bool = False,
    ):
        self.db = database
        self.live_fetcher = live_fetcher
        self.live_services = LiveCityServices()
        self.service_stub = service_stub
        self.planning_enabled = os.environ.get("CITYSENSE_LOCAL_PLANNER") == "1"

    @staticmethod
    def _audit(conn: sqlite3.Connection, actor: str, action: str, entity_type: str, entity_id: str, details: dict) -> None:
        conn.execute(
            "INSERT INTO audits(id,actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (new_id("audit"), actor, action, entity_type, entity_id, encode(details), utc_now()),
        )

    @staticmethod
    def _event_title(metric: str, location: str) -> tuple[str, str]:
        titles = {
            "china_aqi": ("空气质量偏高", "ENVIRONMENT"),
            "european_aqi": ("空气质量指标偏高", "ENVIRONMENT"),
            "congestion_index": ("交通拥堵指数偏高", "TRAFFIC"),
            "traffic_slow_share": ("多处路段通行缓慢", "TRAFFIC"),
            "resource_occupancy": ("公共资源接近满载", "RESOURCE"),
        }
        title, category = titles.get(metric, ("城市运行指标异常", "OPERATIONS"))
        return f"{location} · {title}", category

    @staticmethod
    def _rule_for_metric(conn: sqlite3.Connection, metric: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM rules WHERE metric=? AND enabled=1", (metric,)).fetchone()

    @staticmethod
    def _report_status_for_event(event_status: str | None) -> str:
        return REPORT_STATUS_BY_EVENT_STATUS.get(event_status or "", "RECEIVED")

    @classmethod
    def _sync_report_status(
        cls, conn: sqlite3.Connection, event_id: str, event_status: str, *, stage: str | None = None,
        details: str = "", request_kind: str | None = None,
    ) -> None:
        report = conn.execute("SELECT id,created_at FROM reports WHERE event_id=?", (event_id,)).fetchone()
        if report is None:
            return
        status = stage or cls._report_status_for_event(event_status)
        latest = cls._latest_report_update(conn, report["id"])
        if not latest:
            conn.execute(
                "INSERT INTO report_updates(report_id,stage,created_at) VALUES(?,'RECEIVED',?)",
                (report["id"], report["created_at"]),
            )
        conn.execute("UPDATE reports SET status=? WHERE id=?", (status, report["id"]))
        progress = "AWAITING_VERIFICATION" if event_status == "SIMULATED_COMPLETE" and stage is None else status
        if details or request_kind or progress != (latest["stage"] if latest else "RECEIVED"):
            conn.execute(
                "INSERT INTO report_updates(report_id,stage,details,request_kind,created_at) VALUES(?,?,?,?,?)",
                (report["id"], progress, details, request_kind, utc_now()),
            )

    @staticmethod
    def _latest_report_update(conn: sqlite3.Connection, report_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT id,stage,request_kind FROM report_updates WHERE report_id=? ORDER BY id DESC LIMIT 1",
            (report_id,),
        ).fetchone()

    def _report_by_tracking(self, conn: sqlite3.Connection, token: str, owner: str | None) -> sqlite3.Row:
        token = token.strip().upper()
        if not token or len(token) > 80:
            raise ServiceError("跟踪凭证格式无效。", 400)
        digest = self.db.report_digest("lookup", token)
        row = conn.execute(
            "SELECT r.id,r.event_id,r.issue_type,r.status,r.created_at,e.updated_at,e.status AS event_status,e.severity "
            "FROM reports r JOIN events e ON e.id=r.event_id "
            "WHERE (r.tracking_digest=? OR r.legacy_tracking_digest=?) AND (r.owner_username=? OR r.owner_username IS NULL)",
            (digest, digest, owner),
        ).fetchone()
        if row is None:
            raise ServiceError("没有找到该跟踪编号。", 404)
        return row

    def _report_progress(self, conn: sqlite3.Connection, report: sqlite3.Row) -> dict:
        updates = [dict(row) for row in conn.execute(
            "SELECT stage,created_at FROM report_updates WHERE report_id=? ORDER BY id DESC LIMIT 24",
            (report["id"],),
        )]
        latest = self._latest_report_update(conn, report["id"])
        order = conn.execute(
            "SELECT id FROM work_orders WHERE event_id=? ORDER BY created_at LIMIT 1",
            (report["event_id"],),
        ).fetchone()
        result = {key: report[key] for key in ("issue_type", "status", "event_status", "created_at", "updated_at")}
        result["history"] = updates
        if report["severity"] == "HIGH":
            result["urgent"] = True
        if order:
            result["work_order_id"] = order["id"]
        if report["status"] == "NEEDS_INFO" and latest and latest["request_kind"] in REPORT_REQUESTS:
            result["information_request"] = {"id": latest["id"], "kind": latest["request_kind"]}
        return result

    @staticmethod
    def _report_for_operator(conn: sqlite3.Connection, event_id: str) -> sqlite3.Row:
        report = conn.execute("SELECT id FROM reports WHERE event_id=?", (event_id,)).fetchone()
        if report is None:
            raise ServiceError("只有市民报修可以使用此操作。", 409)
        return report

    def request_report_details(self, event_id: str, body: dict, actor: str) -> dict:
        kind = body.get("kind")
        if not isinstance(kind, str) or kind not in REPORT_REQUESTS:
            raise ServiceError("请选择要补充的资料。")
        with self.db.transaction() as conn:
            self._report_for_operator(conn, event_id)
            now = utc_now()
            if not conn.execute(
                "UPDATE events SET status='WAITING_FOR_DETAILS',updated_at=? WHERE id=? "
                "AND status IN ('OPEN','PENDING_APPROVAL')", (now, event_id),
            ).rowcount:
                raise ServiceError("仅调查中或待审批的报修可以要求补充资料。", 409)
            conn.execute(
                "UPDATE plans SET status='SUPERSEDED' WHERE event_id=? AND status='PENDING_APPROVAL'", (event_id,),
            )
            conn.execute(
                "UPDATE investigation_queue SET status='DONE',updated_at=? WHERE event_id=? AND status='QUEUED'",
                (now, event_id),
            )
            self._sync_report_status(conn, event_id, "WAITING_FOR_DETAILS", request_kind=kind)
            self._audit(conn, actor, "REPORT_DETAILS_REQUESTED", "event", event_id, {"kind": kind})
        return self.get_event(event_id)

    def supplement_report(self, body: dict, actor: str, *, owner: str | None = None) -> dict:
        details = body.get("details")
        request_id = body.get("request_id")
        token = body.get("tracking_code")
        if not isinstance(token, str):
            raise ServiceError("请选择原报修的跟踪编号。")
        if not isinstance(details, str) or not 5 <= len(details.strip()) <= 500:
            raise ServiceError("请填写 5 至 500 字的补充说明。")
        if self._contains_sensitive_identifier(details):
            raise ServiceError("请仅填写公共设施位置或问题说明，避免填写联系方式或证件号码。")
        with self.db.transaction() as conn:
            report = self._report_by_tracking(conn, token, owner)
            request = self._latest_report_update(conn, report["id"])
            if (report["event_status"] != "WAITING_FOR_DETAILS" or not request or request["stage"] != "NEEDS_INFO"
                    or type(request_id) is not int or request_id != request["id"]):
                raise ServiceError("这项补充请求已改变，请重新查询处理进度。", 409)
            now = utc_now()
            conn.execute("UPDATE events SET status='OPEN',updated_at=? WHERE id=?", (now, report["event_id"]))
            self._sync_report_status(conn, report["event_id"], "OPEN", stage="INFO_RECEIVED",
                                     details=details.strip(), request_kind=request["request_kind"])
            self._audit(conn, actor, "REPORT_DETAILS_RECEIVED", "event", report["event_id"], {"request_id": request_id})
            return self._report_progress(conn, self._report_by_tracking(conn, token, owner))

    def record_repair_result(self, event_id: str, body: dict, actor: str) -> dict:
        outcome = body.get("outcome")
        note = body.get("note")
        if outcome not in ("FAILED", "READY") or not isinstance(note, str) or not 8 <= len(note.strip()) <= 500:
            raise ServiceError("请填写 8 至 500 字的维修或核验说明。")
        previous, next_status = ("SIMULATED_COMPLETE", "NEEDS_REPAIR") if outcome == "FAILED" else ("NEEDS_REPAIR", "SIMULATED_COMPLETE")
        with self.db.transaction() as conn:
            report = self._report_for_operator(conn, event_id)
            latest = self._latest_report_update(conn, report["id"])
            if body.get("expected_update_id") != (latest["id"] if latest else None):
                raise ServiceError("处理记录已更新，请刷新详情后重试。", 409)
            now = utc_now()
            if not conn.execute(
                "UPDATE events SET status=?,updated_at=? WHERE id=? AND status=? "
                "AND EXISTS (SELECT 1 FROM work_orders WHERE event_id=? AND status='AWAITING_VERIFICATION')",
                (next_status, now, event_id, previous, event_id),
            ).rowcount:
                raise ServiceError("工单已转到其他阶段，请刷新详情。", 409)
            conn.execute("UPDATE work_orders SET updated_at=? WHERE event_id=?", (now, event_id))
            self._sync_report_status(conn, event_id, next_status,
                                     stage="AWAITING_RECHECK" if outcome == "READY" else None, details=note.strip())
            action = "REPORT_VERIFICATION_FAILED" if outcome == "FAILED" else "REPORT_REPAIR_READY"
            self._audit(conn, actor, action, "event", event_id, {"progress": next_status})
        return self.get_event(event_id)

    @staticmethod
    def _validated_reason(body: dict) -> str:
        reason = str(body.get("reason", "")).strip()
        if len(reason) < 3 or len(reason) > 300:
            raise ServiceError("请填写 3 至 300 个字符的变更原因。")
        return reason

    @staticmethod
    def _record_configuration_change(
        conn: sqlite3.Connection,
        actor: str,
        category: str,
        item_id: str,
        previous_value: Any,
        new_value: Any,
        reason: str,
    ) -> int:
        row = conn.execute(
            "SELECT config_version FROM system_settings WHERE id='citysense'"
        ).fetchone()
        version = row["config_version"] + 1
        now = utc_now()
        conn.execute(
            "UPDATE system_settings SET config_version=?,updated_at=?,updated_by=? WHERE id='citysense'",
            (version, now, actor),
        )
        conn.execute(
            "INSERT INTO configuration_changes(id,config_version,category,item_id,previous_value,new_value,reason,actor,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                new_id("config"),
                version,
                category,
                item_id,
                encode(previous_value),
                encode(new_value),
                reason,
                actor,
                now,
            ),
        )
        CitySenseService._audit(
            conn,
            actor,
            "CONFIGURATION_UPDATED",
            category,
            item_id,
            {"version": version, "previous": previous_value, "new": new_value, "reason": reason},
        )
        return version

    @staticmethod
    def _ensure_tool_enabled(conn: sqlite3.Connection, tool_id: str) -> None:
        row = conn.execute("SELECT enabled FROM action_tools WHERE id=?", (tool_id,)).fetchone()
        if row is None or not row["enabled"]:
            raise ServiceError(f"动作工具“{tool_id}”已停用，不能审批或执行此方案。", 409)

    @classmethod
    def _ensure_plan_tools_enabled(cls, conn: sqlite3.Connection, plan: sqlite3.Row) -> None:
        for action in decode(plan["actions_json"], []):
            if not isinstance(action, dict) or not isinstance(action.get("type"), str):
                raise ServiceError("方案包含无效动作，无法继续审批。", 409)
            cls._ensure_tool_enabled(conn, action["type"])

    @staticmethod
    def _location_parts(location: str) -> tuple[str, ...]:
        location = location.replace("（徐家汇附近网格）", " · 徐家汇附近网格")
        return tuple(" ".join(part.casefold().split()) for part in location.split("·") if part.strip())

    @classmethod
    def _same_area(cls, first: str, second: str) -> bool:
        left = cls._location_parts(first)
        right = cls._location_parts(second)
        if left == right:
            return True
        common = 0
        for a, b in zip(left, right):
            if a != b:
                break
            common += 1
        return common >= 2 and common in {len(left), len(right)}

    @staticmethod
    def _observation_is_current(row: sqlite3.Row | dict, now: datetime | None = None) -> bool:
        if row["quality"] in {"INVALID", "MISSING", "ERROR"}:
            return False
        if row["source_status"] != "ONLINE" and not (row["simulated"] and row["source_status"] == "FALLBACK"):
            return False
        try:
            observed_at = datetime.fromisoformat(str(row["observed_at"]).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return False
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        age = (now or datetime.now(timezone.utc)) - observed_at.astimezone(timezone.utc)
        ttl = OBSERVATION_TTL.get(row["metric"], timedelta(hours=1))
        return timedelta(minutes=-5) <= age <= ttl

    def _detect_event(self, conn: sqlite3.Connection, observation_id: str, actor: str) -> dict | None:
        observation = conn.execute("SELECT * FROM observations WHERE id=?", (observation_id,)).fetchone()
        if observation is None:
            return None
        rule = self._rule_for_metric(conn, observation["metric"])
        if rule is None or not (observation["value"] > rule["threshold"]):
            return None
        active_candidates = conn.execute(
            "SELECT * FROM events WHERE metric=? AND status NOT IN ('RESOLVED','CANCELLED','SIMULATED_COMPLETE') AND detected_at >= ? ORDER BY detected_at DESC",
            (observation["metric"], (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()),
        ).fetchall()
        observation_location = self._location_parts(observation["location"])
        active = next((row for row in active_candidates if self._location_parts(row["location"]) == observation_location), None)
        if active:
            if active["status"] == "OPEN":
                now = utc_now()
                summary = f"{observation['label']}为 {observation['value']:g}{observation['unit']}，超过规则阈值 {rule['threshold']:g}{rule['unit']}。来源和数据新鲜度需由运营人员核验。"
                conn.execute(
                    "UPDATE events SET value=?,unit=?,summary=?,source_observation_id=?,updated_at=? WHERE id=?",
                    (observation["value"], observation["unit"], summary, observation_id, now, active["id"]),
                )
                self._audit(conn, actor, "RULE_EVENT_UPDATED", "event", active["id"], {"metric": observation["metric"], "value": observation["value"], "observation_id": observation_id})
            return {"id": active["id"], "created": False, "duplicate": True}
        title, category = self._event_title(observation["metric"], observation["location"])
        event_id = new_id("evt")
        summary = f"{observation['label']}为 {observation['value']:g}{observation['unit']}，超过规则阈值 {rule['threshold']:g}{rule['unit']}。来源和数据新鲜度需由运营人员核验。"
        now = utc_now()
        conn.execute(
            "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at,source_observation_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, title, category, observation["metric"], observation["value"], observation["unit"], rule["severity"], "OPEN", observation["location"], summary, now, now, observation_id),
        )
        self._audit(conn, actor, "RULE_EVENT_CREATED", "event", event_id, {"metric": observation["metric"], "threshold": rule["threshold"], "value": observation["value"]})
        self._queue_investigation(conn, event_id, now)
        return {"id": event_id, "created": True, "duplicate": False}

    @staticmethod
    def _queue_investigation(conn: sqlite3.Connection, event_id: str, now: str) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO investigation_queue(event_id,status,updated_at) VALUES(?,'QUEUED',?)",
            (event_id, now),
        )

    @staticmethod
    def _escalate(conn: sqlite3.Connection, event_id: str, reason: str, now: str) -> None:
        conn.execute(
            "INSERT INTO event_escalations(event_id,reason,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(event_id) DO UPDATE SET reason=excluded.reason,updated_at=excluded.updated_at",
            (event_id, reason, now),
        )

    def run_next_investigation(self) -> bool:
        with self.db.reader() as conn:
            job = conn.execute(
                "SELECT q.event_id FROM investigation_queue q JOIN events e ON e.id=q.event_id WHERE q.status='QUEUED' "
                "ORDER BY CASE WHEN e.category='CITIZEN_REPORT' AND e.severity='HIGH' THEN 0 ELSE 1 END,q.updated_at LIMIT 1"
            ).fetchone()
        if job is None:
            return False
        event_id = job["event_id"]
        actor = "自动调查"
        try:
            self.investigate(event_id, actor, queued=True)
        except (sqlite3.Error, ServiceError):
            with self.db.transaction() as conn:
                now = utc_now()
                job = conn.execute(
                    "UPDATE investigation_queue SET attempts=attempts+1,updated_at=?,"
                    "status=CASE WHEN attempts>=1 THEN 'FAILED' ELSE 'QUEUED' END "
                    "WHERE event_id=? AND status='QUEUED' RETURNING status",
                    (now, event_id),
                ).fetchone()
                if job and job["status"] == "FAILED":
                    self._escalate(conn, event_id, "自动调查重试失败，请人工核查。", now)
                    self._audit(conn, actor, "INVESTIGATION_FAILED", "event", event_id, {"attempts": 2})
        return True

    def run_next_model_plan(self) -> bool:
        with self.db.reader() as conn:
            ready = conn.execute(
                "SELECT 1 FROM investigation_planning WHERE status='QUEUED' OR "
                "(status='RUNNING' AND julianday(started_at)<julianday('now','-25 seconds')) LIMIT 1"
            ).fetchone()
        if not ready:
            return False
        now = datetime.now(timezone.utc)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE investigation_planning SET status='DONE',completed_at=?,result_json=? WHERE status='RUNNING' "
                "AND julianday(started_at)<julianday(?,'-25 seconds')",
                (now.isoformat(), encode({"status": "degraded", "message": "模型调查超时，已保留规则结果。"}), now.isoformat()),
            )
            job = conn.execute(
                "SELECT p.investigation_id,p.created_at,e.category FROM investigation_planning p "
                "JOIN investigations i ON i.id=p.investigation_id JOIN events e ON e.id=i.event_id "
                "WHERE p.status='QUEUED' ORDER BY p.created_at LIMIT 1"
            ).fetchone()
            if job is None:
                return True
            token = now.isoformat()
            conn.execute("UPDATE investigation_planning SET status='RUNNING',started_at=? WHERE investigation_id=?",
                         (token, job["investigation_id"]))
            evidence = conn.execute(
                "SELECT ev.id,o.metric,o.value,o.simulated FROM evidence ev "
                "JOIN observations o ON o.id=ev.source_ref JOIN sources s ON s.id=o.source_id AND s.enabled=1 "
                "WHERE ev.investigation_id=? ORDER BY ev.rowid LIMIT 6", (job["investigation_id"],),
            ).fetchall()
        wait = (now - datetime.fromisoformat(job["created_at"])).total_seconds()
        if wait > 30:
            result = {"status": "degraded", "message": "模型调查队列等待超时，已保留规则结果。"}
        else:
            result = choose_check(job["category"], [dict(row) for row in evidence])
            if result["status"] == "ready" and result["evidence_ids"]:
                result["readings"] = self._followup_readings(job["investigation_id"], result["evidence_ids"][0])
                if not result["readings"]:
                    result["status"] = "degraded"
                    result["message"] = "首选核验缺少当前观测，暂请人工核查。"
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE investigation_planning SET status='DONE',completed_at=?,result_json=? "
                "WHERE investigation_id=? AND status='RUNNING' AND started_at=?",
                (utc_now(), encode(result), job["investigation_id"], token),
            )
        return True

    def _followup_readings(self, investigation_id: str, evidence_id: str) -> list[dict]:
        with self.db.reader() as conn:
            readings = conn.execute(
                "SELECT o.metric,o.label,o.value,o.unit,o.observed_at,o.quality,o.simulated,s.status AS source_status "
                "FROM evidence e JOIN observations basis ON basis.id=e.source_ref "
                "JOIN observations o ON o.source_id=basis.source_id AND o.metric=basis.metric "
                "AND o.simulated=basis.simulated AND o.location=basis.location "
                "JOIN sources s ON s.id=o.source_id AND s.enabled=1 "
                "WHERE e.id=? AND e.investigation_id=? "
                "ORDER BY julianday(o.observed_at) DESC LIMIT 3",
                (evidence_id, investigation_id),
            ).fetchall()
        fields = ("label", "value", "unit", "observed_at", "simulated")
        return [{key: row[key] for key in fields} for row in readings if self._observation_is_current(row)]

    def claim_escalation(self, event_id: str, actor: str) -> dict:
        with self.db.transaction() as conn:
            pending = conn.execute(
                "SELECT x.*,e.status FROM event_escalations x JOIN events e ON e.id=x.event_id WHERE x.event_id=?",
                (event_id,),
            ).fetchone()
            if pending is None or pending["status"] in {"RESOLVED", "CANCELLED"}:
                raise ServiceError("没有可接管的升级事件。", 409)
            if not pending["assigned_to"]:
                conn.execute("UPDATE event_escalations SET assigned_to=?,updated_at=? WHERE event_id=?", (actor, utc_now(), event_id))
                self._audit(conn, actor, "ESCALATION_CLAIMED", "event", event_id, {})
        return self.get_event(event_id)

    def observation_history(self, metric: str, *, public: bool = False) -> dict:
        if metric not in (OPEN_METRICS if public else HISTORY_METRICS):
            raise ServiceError("该指标未开放。", 404)
        source_id, label = HISTORY_METRICS[metric]
        simulated = source_id.startswith("citysense-mock-")
        with self.db.reader() as conn:
            rows = conn.execute(
                "WITH samples AS (SELECT o.*, ROW_NUMBER() OVER ("
                "PARTITION BY o.source_id,julianday(o.observed_at),o.location ORDER BY o.rowid DESC) AS revision "
                "FROM observations o JOIN sources s ON s.id=o.source_id "
                "WHERE s.enabled=1 AND o.source_id=? AND o.metric=? AND o.simulated=? "
                "AND o.observed_at>=? AND julianday(o.observed_at)<=julianday('now')) "
                "SELECT strftime('%Y-%m-%dT%H:00:00+08:00',observed_at,'+8 hours') AS hour, "
                "ROUND(AVG(value),1) AS average,COUNT(*) AS samples,MAX(unit) AS unit "
                "FROM samples WHERE revision=1 GROUP BY hour ORDER BY hour",
                (source_id, metric, int(simulated), (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()),
            ).fetchall()
        return {
            "district": "徐汇区",
            "metric": metric,
            "label": label,
            "simulated": simulated,
            "points": [dict(row) for row in rows],
            **({"source": OPEN_METRICS[metric]} if public else {}),
        }

    def bootstrap(self) -> dict:
        with self.db.reader() as conn:
            observations = conn.execute(
                "SELECT o.*, s.name AS source_name, "
                "CASE WHEN s.enabled=1 THEN s.status ELSE 'DISABLED' END AS source_status, "
                "s.enabled AS source_enabled "
                "FROM observation_metrics m JOIN observations o ON o.rowid=(SELECT o2.rowid FROM observations o2 "
                f"WHERE o2.metric=m.metric ORDER BY {LATEST_OBSERVATION_ORDER} LIMIT 1) JOIN sources s ON s.id=o.source_id "
                "ORDER BY julianday(o.observed_at) DESC"
            ).fetchall()
            sources = conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
            rules = conn.execute("SELECT * FROM rules ORDER BY severity DESC,name").fetchall()
            tools = conn.execute("SELECT * FROM action_tools ORDER BY name").fetchall()
            settings = conn.execute("SELECT * FROM system_settings WHERE id='citysense'").fetchone()
            config_changes = conn.execute(
                "SELECT * FROM configuration_changes ORDER BY config_version DESC LIMIT 20"
            ).fetchall()
            events = conn.execute(EVENT_QUEUE_SELECT + EVENT_QUEUE_ORDER + " LIMIT 100").fetchall()
            counts = {row["status"]: row["count"] for row in conn.execute("SELECT status,COUNT(*) AS count FROM events GROUP BY status")}
            reports = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
            audits = conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0]
            forecast = self._latest_forecast(conn)
        alert_rows = self.public_alerts()
        changes = []
        for row in config_changes:
            item = as_dict(row)
            item["old_value"] = decode(item.pop("previous_value"), None)
            item["new_value"] = decode(item.pop("new_value"), None)
            changes.append(item)
        return {
            "observations": [{**self._observation(as_dict(row)), 'current': self._observation_is_current(row) and row['source_status'] == 'ONLINE' and row['source_enabled']} for row in observations],
            "forecast": forecast,
            "sources": [self._source(as_dict(row)) for row in sources],
            "rules": [self._rule(as_dict(row)) for row in rules],
            "events": [self._event(as_dict(row)) for row in events],
            "alerts": alert_rows,
            "tools": [self._tool(as_dict(row)) for row in tools],
            "strategy": {
                "allow_simulated_evidence": bool(settings["allow_simulated_evidence"]),
                "human_approval_required": True,
            },
            "config_version": settings["config_version"],
            "config_changes": changes,
            "stats": {
                "pending": counts.get("PENDING_APPROVAL", 0),
                "open": counts.get("OPEN", 0),
                "in_progress": counts.get("IN_PROGRESS", 0),
                "simulated_complete": counts.get("SIMULATED_COMPLETE", 0),
                "resolved": counts.get("RESOLVED", 0),
                "reports": reports,
                "audits": audits,
            },
        }

    def public_alerts(self, limit: int = 20, *, citizen: bool = False, course_mode: bool = False) -> list[dict]:
        if citizen:
            with self.db.reader() as conn:
                notices = conn.execute(
                    "SELECT e.id,e.category,e.title,e.location,e.severity,e.status,e.detected_at,"
                    "o.observed_at,o.simulated,o.metric,o.quality,s.status AS source_status,p.published_at,"
                    "json_extract(a.receipt_json,'$.reference') AS reference "
                    "FROM published_notices p JOIN events e ON e.id=p.event_id "
                    "JOIN actions a ON a.id=p.action_id "
                    "JOIN observations o ON o.id=p.observation_id JOIN sources s ON s.id=o.source_id "
                    "WHERE s.enabled=1 AND (o.simulated=0 OR ?) AND e.status NOT IN ('RESOLVED','CANCELLED') "
                    "ORDER BY p.published_at DESC,p.rowid DESC LIMIT ?",
                    (course_mode and self.service_stub, max(1, min(limit, 50))),
                ).fetchall()
            return [
                {key: row[key] for key in (
                    "id", "category", "title", "location", "severity", "status", "detected_at", "published_at", "reference",
                )}
                for row in notices if self._observation_is_current(row)
            ]
        with self.db.reader() as conn:
            rows = conn.execute(
                "SELECT e.id,e.category,e.title,e.location,e.severity,e.status,e.detected_at,"
                "COALESCE(o.simulated,1) AS simulated,o.metric AS source_metric "
                "FROM events e LEFT JOIN observations o ON o.id=e.source_observation_id "
                "LEFT JOIN sources s ON s.id=o.source_id "
                "WHERE e.category IN ('ENVIRONMENT','TRAFFIC','RESOURCE') "
                "AND e.status IN ('OPEN','IN_PROGRESS','PENDING_APPROVAL','SIMULATED_COMPLETE') "
                "AND (e.source_observation_id IS NULL OR s.enabled=1) "
                "ORDER BY e.updated_at DESC LIMIT ?",
                (max(1, min(limit, 50)),),
            ).fetchall()
        return [
            {**as_dict(row), "simulated": bool(row["simulated"])}
            for row in rows
        ]

    def list_events(self, status: str | None = None) -> list[dict]:
        with self.db.reader() as conn:
            if status and status != "ALL":
                rows = conn.execute(EVENT_QUEUE_SELECT + "WHERE e.status=? ORDER BY e.detected_at DESC", (status,)).fetchall()
            else:
                rows = conn.execute(EVENT_QUEUE_SELECT + EVENT_QUEUE_ORDER).fetchall()
            return [self._event(as_dict(row)) for row in rows]

    def get_event(self, event_id: str) -> dict:
        with self.db.reader() as conn:
            conn.execute("BEGIN")
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if event is None:
                raise ServiceError("找不到该事件。", 404)
            investigation = conn.execute("SELECT * FROM investigations WHERE event_id=? ORDER BY started_at DESC,rowid DESC LIMIT 1", (event_id,)).fetchone()
            planner = None
            evidence = []
            verifications = []
            if investigation:
                planner = conn.execute(
                    "SELECT status,result_json FROM investigation_planning WHERE investigation_id=?", (investigation["id"],)
                ).fetchone()
                evidence = conn.execute(
                    "SELECT e.*,s.name AS source_name FROM evidence e JOIN sources s ON s.id=e.source_id WHERE investigation_id=? ORDER BY observed_at DESC",
                    (investigation["id"],),
                ).fetchall()
                verifications = conn.execute(
                    "SELECT * FROM cause_verifications WHERE investigation_id=? ORDER BY rowid DESC LIMIT 10",
                    (investigation["id"],),
                ).fetchall()
            plans = conn.execute("SELECT * FROM plans WHERE event_id=? ORDER BY version DESC", (event_id,)).fetchall()
            approvals = conn.execute(
                "SELECT a.*,p.title AS plan_title FROM approvals a JOIN plans p ON p.id=a.plan_id WHERE a.event_id=? ORDER BY a.decided_at DESC",
                (event_id,),
            ).fetchall()
            actions = conn.execute("SELECT * FROM actions WHERE event_id=? ORDER BY created_at DESC", (event_id,)).fetchall()
            queue_status = conn.execute("SELECT status,attempts,updated_at FROM investigation_queue WHERE event_id=?", (event_id,)).fetchone()
            escalation = conn.execute("SELECT reason,assigned_to,updated_at FROM event_escalations WHERE event_id=?", (event_id,)).fetchone()
            orders = conn.execute("SELECT * FROM work_orders WHERE event_id=? ORDER BY created_at", (event_id,)).fetchall()
            action_tools = {
                row["id"]: bool(row["enabled"])
                for row in conn.execute("SELECT id,enabled FROM action_tools")
            }
            report = None
            if event["category"] == "CITIZEN_REPORT":
                report_row = conn.execute(
                    "SELECT id,event_id,issue_type,description,location,status,created_at "
                    "FROM reports WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if report_row:
                    report = as_dict(report_row)
                    latest = self._latest_report_update(conn, report["id"])
                    report["latest_update_id"] = latest["id"] if latest else None
                    report["updates"] = [dict(row) for row in conn.execute(
                        "SELECT stage,request_kind,details,created_at FROM report_updates "
                        "WHERE report_id=? AND (details<>'' OR request_kind IS NOT NULL) ORDER BY id DESC LIMIT 12",
                        (report["id"],),
                    )]
        result = self._event(as_dict(event))
        result["investigation"] = self._investigation(as_dict(investigation))
        if planner:
            result["investigation"]["planning"] = decode(planner["result_json"], {"status": planner["status"].lower()})
        if investigation:
            result["investigation"]["cause_verifications"] = [
                {**dict(row), "source_label": CAUSE_SOURCES[row["source_type"]], "exercise": bool(row["exercise"])}
                for row in verifications
            ]
        result["evidence"] = [self._evidence(as_dict(item)) for item in evidence]
        result["plans"] = [self._plan(as_dict(item)) for item in plans]
        result["approvals"] = [self._approval(as_dict(item)) for item in approvals]
        if result["plans"] and result["plans"][0]["status"] == "APPROVED":
            current_plan = result["plans"][0]
            approval = next((
                item for item in approvals if item["plan_id"] == current_plan["id"] and item["decision"] == "APPROVE"
            ), None)
            if approval:
                current_plan["approval_valid_until"] = (datetime.fromisoformat(approval["decided_at"]) + timedelta(days=1)).isoformat()
                current_plan["staff_approved"] = bool(approval["plan_digest"] and approval["approver"].startswith("reviewer:"))
        result["actions"] = [self._action(as_dict(item)) for item in actions]
        result["investigation_queue"] = as_dict(queue_status)
        result["escalation"] = as_dict(escalation)
        result["work_orders"] = [as_dict(item) for item in orders]
        result["action_tools"] = action_tools
        result["report"] = report
        return result

    def query_city(self, question: str, *, citizen: bool = False, service_stub: bool = False, course_mode: bool = False) -> dict:
        text = (question or "").strip()
        if not text or len(text) > 200:
            raise ServiceError("请输入想查询的城市信息。")
        with self.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.*, s.name AS source_name, s.status AS source_status, s.enabled AS source_enabled "
                "FROM observation_metrics m JOIN observations o ON o.rowid=(SELECT o2.rowid FROM observations o2 "
                "JOIN sources s2 ON s2.id=o2.source_id AND s2.enabled=1 WHERE o2.metric=m.metric "
                f"ORDER BY {LATEST_OBSERVATION_ORDER} LIMIT 1) JOIN sources s ON s.id=o.source_id ORDER BY m.metric"
            ).fetchall()
            forecast = self._latest_forecast(conn) if not citizen else None
            if forecast and not forecast.get("source_enabled"):
                forecast = None
            query_sources = dict(conn.execute(
                "SELECT id,enabled FROM sources WHERE id IN ('amap-traffic','citysense-mock-traffic','open-meteo-weather')"
            ).fetchall())
            stub_metrics = set()
            if citizen and service_stub:
                enabled = {row["id"] for row in conn.execute("SELECT id FROM sources WHERE enabled=1 AND simulated=1")}
                stub_metrics = {metric for metric, (source, _) in HISTORY_METRICS.items()
                                if source in enabled and source in MOCK_SERIES_SOURCES}
        items = []
        for row in rows:
            item = self._observation(as_dict(row))
            item['current'] = self._observation_is_current(row) and row['source_status'] == 'ONLINE' and row['source_enabled']
            items.append(item)
        return summarize_city_query(
            text, items, forecast, citizen=citizen, live_services=self.live_services,
            traffic_enabled=bool(query_sources.get("amap-traffic")),
            service_stub=service_stub, stub_metrics=stub_metrics, course_mode=course_mode,
            course_traffic_enabled=bool(query_sources.get("citysense-mock-traffic")),
            weather_model_enabled=bool(query_sources.get("open-meteo-weather")),
        )

    @staticmethod
    def _latest_forecast(conn):
        row = conn.execute("SELECT f.*,s.status AS source_status,s.enabled AS source_enabled FROM weather_forecasts f JOIN sources s ON s.id='open-meteo-weather' ORDER BY f.fetched_at DESC,f.rowid DESC LIMIT 1").fetchone()
        if not row:
            return None
        forecast = decode(row['data_json'], {})
        fetched = datetime.fromisoformat(row['fetched_at'])
        now = datetime.now(timezone.utc)
        forecast['hourly'] = [item for item in forecast.get('hourly', []) if item.get('valid_at') and datetime.fromisoformat(item['valid_at']).astimezone(timezone.utc) >= now - timedelta(hours=1)]
        today = (now + timedelta(hours=8)).date().isoformat()
        forecast['daily'] = [item for item in forecast.get('daily', []) if item.get('date', '') >= today]
        forecast.update({'fetched_at': row['fetched_at'], 'source_name': 'Open-Meteo 天气预报', 'location': LOCATION,
                         'source_enabled': bool(row['source_enabled']),
                         'current': row['source_status'] == 'ONLINE' and row['source_enabled'] and now - fetched <= timedelta(hours=3)})
        return forecast

    def submit_report(self, body: dict, actor: str, *, owner: str | None = None) -> dict:
        issue_type = str(body.get("issue_type", "")).strip()
        description = str(body.get("description", "")).strip()
        location = str(body.get("location", "")).strip()
        key = str(body.get("idempotency_key", "")).strip()
        urgent_selected = body.get("urgent", False)
        if type(urgent_selected) is not bool:
            raise ServiceError("紧急报修选项无效。")
        if body.get("confirmed") is not True:
            raise ServiceError("请先确认提交报修。")
        if issue_type not in {"道路设施", "环境卫生", "公共资源", "照明设施", "其他"}:
            raise ServiceError("请选择有效的问题类型。")
        if len(description) < 5 or len(description) > 1000:
            raise ServiceError("问题描述请填写 5 至 1000 个字符。")
        if not location or len(location) > 160:
            raise ServiceError("请填写问题地点（最多 160 个字符）。")
        if self._contains_sensitive_identifier(description) or self._contains_sensitive_identifier(location):
            raise ServiceError("请移除联系电话、邮箱或身份证号码后再提交。")
        if not key or len(key) > 128:
            raise ServiceError("提交编号缺失，请刷新页面后重试。")
        if "contact" in body and str(body.get("contact", "")).strip():
            raise ServiceError("试点报修暂不收集联系电话。")
        fingerprint = {"issue_type": issue_type, "description": description, "location": location}
        if urgent_selected:
            fingerprint["urgent"] = True
        request_digest = self.db.report_digest("report-payload", encode(fingerprint))
        urgent = urgent_selected or bool(URGENT_REPORT_TERMS.search(NEGATED_URGENT_TERMS.sub("", description)))
        with self.db.transaction() as conn:
            idempotency_digest = self.db.report_digest("submission", encode([owner, key]) if owner else key)
            existing = conn.execute(
                "SELECT r.*,e.status AS event_status,e.severity FROM reports r "
                "JOIN events e ON e.id=r.event_id WHERE r.idempotency_digest=?",
                (idempotency_digest,),
            ).fetchone()
            if existing:
                if not hmac.compare_digest(existing["request_digest"], request_digest):
                    raise ServiceError("该提交编号已用于其他报修内容，请重新提交。", 409)
                return {
                    "id": existing["id"],
                    "event_id": existing["event_id"],
                    "tracking_code": self.db.report_tracking_code(idempotency_digest),
                    "issue_type": existing["issue_type"],
                    "status": self._report_status_for_event(existing["event_status"]),
                    "created_at": existing["created_at"],
                    "urgent": existing["severity"] == "HIGH",
                }
            try:
                idempotency_uuid = uuid.UUID(key)
            except (ValueError, AttributeError):
                raise ServiceError("提交编号必须是随机 UUID。") from None
            if idempotency_uuid.version != 4:
                raise ServiceError("提交编号必须是随机 UUID。")
            report_id = new_id("report")
            event_id = new_id("evt")
            tracking = self.db.report_tracking_code(idempotency_digest)
            now = utc_now()
            title = f"市民报修 · {issue_type}"
            conn.execute(
                "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, title, "CITIZEN_REPORT", "citizen_report", 0, "件", "HIGH" if urgent else "MEDIUM",
                 "OPEN", REPORT_REGION, REPORT_EVENT_SUMMARY, now, now),
            )
            conn.execute(
                "INSERT INTO reports(id,event_id,tracking_digest,legacy_tracking_digest,issue_type,description,location,contact,status,idempotency_digest,request_digest,created_at,owner_username) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (report_id, event_id, self.db.report_digest("lookup", tracking), None, issue_type, description, location, "", "RECEIVED", idempotency_digest, request_digest, now, owner),
            )
            self._sync_report_status(conn, event_id, "OPEN")
            self._audit(conn, actor, "CITIZEN_REPORT_SUBMITTED", "report", report_id, {"event_id": event_id, "issue_type": issue_type})
            if urgent:
                self._escalate(conn, event_id, URGENT_REPORT_REASON, now)
                self._audit(conn, actor, "URGENT_REPORT_ROUTED", "event", event_id, {"report_id": report_id})
            self._queue_investigation(conn, event_id, now)
            return {
                "id": report_id,
                "event_id": event_id,
                "tracking_code": tracking,
                "issue_type": issue_type,
                "status": "RECEIVED",
                "created_at": now,
                "urgent": urgent,
            }

    def lookup_report(self, tracking_code: str, *, owner: str | None = None) -> dict:
        with self.db.reader() as conn:
            conn.execute("BEGIN")
            return self._report_progress(conn, self._report_by_tracking(conn, tracking_code, owner))

    def get_report(self, tracking_code: str) -> dict:
        return self.lookup_report(tracking_code)

    @staticmethod
    def _contains_sensitive_identifier(value: str) -> bool:
        return bool(
            re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", value)
            or re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", value)
            or re.search(r"(?<!\d)\d{17}[\dXx](?!\d)", value)
            or re.search(r"\d{1,5}\s*(?:弄|幢|栋|室|单元)|\d{1,5}\s*号\s*(?:楼|室|栋|弄|单元)", value)
            or re.search(r"(?i)\b(?:apt\.?|suite)\s*\d+", value)
        )

    def simulate_observation(self, body: dict, actor: str) -> dict:
        metric = str(body.get("metric", "")).strip()
        try:
            value = float(body.get("value"))
        except (TypeError, ValueError):
            raise ServiceError("观测值必须是数字。")
        specs = {
            "european_aqi": ("AQI", "AQI", "open-meteo-air", "上海 · 徐汇区"),
            "congestion_index": ("拥堵指数", "指数", "citysense-mock-traffic", "上海 · 徐汇区 · 漕溪路"),
            "resource_occupancy": ("资源占用率", "%", "citysense-mock-resources", "上海 · 徐汇区 · 漕河泾服务站"),
        }
        if metric not in specs or not math.isfinite(value) or value < 0 or value > 500:
            raise ServiceError("请选择 AQI、拥堵指数或资源占用率，并填写 0 至 500 的数值。")
        if metric == "resource_occupancy" and value > 100:
            raise ServiceError("资源占用率须在 0% 至 100% 之间。")
        label, unit, source_id, location = specs[metric]
        if metric == "congestion_index" and body.get("road"):
            road = body["road"]
            if not isinstance(road, str) or road not in COURSE_ROAD_SCENARIOS:
                raise ServiceError("请选择可用的交通演练路段。")
            location = f"{REPORT_REGION} · {road}"
        observation_id = new_id("obs")
        now = utc_now()
        with self.db.transaction() as conn:
            source = conn.execute("SELECT enabled FROM sources WHERE id=?", (source_id,)).fetchone()
            if source is None or not source["enabled"]:
                raise ServiceError("该数据源已停用，无法添加演练观测。", 409)
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) VALUES(?,?,?,?,?,?,?,?,?,1)",
                (observation_id, source_id, metric, label, value, unit, location, now, "SIMULATED"),
            )
            outcome = self._detect_event(conn, observation_id, actor)
            self._audit(conn, actor, "SIMULATED_OBSERVATION_ADDED", "observation", observation_id, {"metric": metric, "value": value, "event": outcome})
        return {"observation_id": observation_id, "event": outcome, "observation": self.get_observation(observation_id)}

    def get_observation(self, observation_id: str) -> dict:
        with self.db.reader() as conn:
            row = conn.execute("SELECT o.*,s.name AS source_name,s.status AS source_status FROM observations o JOIN sources s ON s.id=o.source_id WHERE o.id=?", (observation_id,)).fetchone()
        return self._observation(as_dict(row))

    def refresh_traffic(self, actor: str) -> None:
        with self.db.reader() as conn:
            if not conn.execute("SELECT enabled FROM sources WHERE id='amap-traffic'").fetchone()["enabled"]:
                return
        reading = self.live_services.traffic_observation()
        now = utc_now()
        with self.db.transaction() as conn:
            enabled = conn.execute("SELECT enabled FROM sources WHERE id='amap-traffic'").fetchone()["enabled"]
            if not enabled:
                return
            if reading is None:
                conn.execute(
                    "UPDATE sources SET status='FALLBACK',detail='暂未取得徐家汇周边路况' WHERE id='amap-traffic'"
                )
                return
            conn.execute(
                "UPDATE sources SET status='ONLINE',last_sync=?,detail='已采集高德覆盖路段的通行状态' WHERE id='amap-traffic'",
                (now,),
            )
            observation_id = new_id("obs")
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                "VALUES(?,'amap-traffic','traffic_slow_share','通行缓慢路段占比',?,'%','上海 · 徐汇区 · 徐家汇',?,'GOOD',0)",
                (observation_id, reading["value"], reading["observed_at"]),
            )
            self._detect_event(conn, observation_id, actor)

    def refresh_mock_resources(self, actor: str, *, backfill: bool = False, detect_events: bool = True) -> None:
        now = datetime.now(timezone.utc)
        slot = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
        with self.db.transaction() as conn:
            for source_id, sample in MOCK_SERIES_SOURCES.items():
                if not conn.execute("SELECT enabled FROM sources WHERE id=?", (source_id,)).fetchone()["enabled"]:
                    continue
                offsets = range(24 * 12 - 1, -1, -1) if backfill else (0,)
                for offset in offsets:
                    observed_at = slot - timedelta(minutes=offset * 5)
                    for metric, label, value, unit, site in sample(observed_at):
                        observation_id = f"mock-{metric}-{int(observed_at.timestamp())}"
                        saved = conn.execute(
                            "INSERT OR IGNORE INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                            "VALUES(?,?,?,?,?,?,?,?,'SIMULATED',1)",
                            (observation_id, source_id, metric, label, value, unit, f"{REPORT_REGION} · {site}", observed_at.isoformat()),
                        )
                        if saved.rowcount and detect_events and not offset:
                            self._detect_event(conn, observation_id, actor)
                conn.execute("UPDATE sources SET status='ONLINE',last_sync=? WHERE id=?", (slot.isoformat(), source_id))

    def refresh_data(self, actor: str) -> dict:
        with self.db.reader() as conn:
            initial_enabled = {
                row["id"]: bool(row["enabled"])
                for row in conn.execute(SYNC_SOURCES_SQL, SYNC_SOURCE_IDS)
            }
        try:
            if not any(initial_enabled.values()):
                payload = {"live": False}
            elif self.live_fetcher is fetch_city_data:
                payload = self.live_fetcher(
                    include_air=initial_enabled.get("open-meteo-air", False),
                    include_weather=initial_enabled.get("open-meteo-weather", False),
                    include_shanghai_air=initial_enabled.get("shanghai-air", False),
                )
            else:
                payload = self.live_fetcher()
        except Exception:
            payload = {"live": False}
        now = utc_now()
        specs = {
            'china_aqi': ('中国 AQI · 徐汇区', 'AQI'),
            'european_aqi': ('欧洲 AQI', 'AQI'), 'pm2_5': ('PM2.5', 'µg/m³'), 'pm10': ('PM10', 'µg/m³'),
            'nitrogen_dioxide': ('二氧化氮', 'µg/m³'), 'ozone': ('臭氧', 'µg/m³'), 'sulphur_dioxide': ('二氧化硫', 'µg/m³'), 'carbon_monoxide': ('一氧化碳', 'µg/m³'),
            'temperature_2m': ('气温', '°C'), 'relative_humidity_2m': ('相对湿度', '%'), 'apparent_temperature': ('体感温度', '°C'),
            'precipitation': ('降水量', 'mm'), 'rain': ('降雨量', 'mm'), 'showers': ('阵雨量', 'mm'), 'snowfall': ('降雪量', 'cm'),
            'weather_code': ('天气状况', 'WMO代码'), 'cloud_cover': ('云量', '%'), 'surface_pressure': ('地面气压', 'hPa'),
            'wind_speed_10m': ('风速', 'm/s'), 'wind_direction_10m': ('风向', '°'), 'wind_gusts_10m': ('阵风', 'm/s'),
        }
        ids = []
        with self.db.transaction() as conn:
            current_enabled = {
                row["id"]: bool(row["enabled"])
                for row in conn.execute(SYNC_SOURCES_SQL, SYNC_SOURCE_IDS)
            }
            enabled = [entry for entry in SYNC_SOURCES if initial_enabled.get(entry[0]) and current_enabled.get(entry[0])]
            synced = set()
            readings = []
            for source_id, prefix, metrics, location in enabled:
                ok = bool(payload.get(f"{prefix}_live", payload.get("live") if prefix != "shanghai_air" else False))
                if ok:
                    synced.add(source_id)
                    observed_at = payload.get(f"{prefix}_observed_at") or payload.get("observed_at") or now
                    interval = payload.get(f"{prefix}_interval_seconds")
                    readings.extend((source_id, metric, location, observed_at, interval) for metric in metrics if payload.get(metric) is not None)
                success_detail = '已同步官方分区实时报' if prefix == 'shanghai_air' else '已同步外部网格估算'
                conn.execute(
                    "UPDATE sources SET status=?, simulated=CASE WHEN ? THEN 0 ELSE simulated END, "
                    "last_sync=CASE WHEN ? THEN ? ELSE last_sync END, detail=? WHERE id=?",
                    ('ONLINE' if ok else 'FALLBACK', ok, ok, now, success_detail if ok else '刷新失败，保留先前数据', source_id),
                )
            for source_id, metric, location, observed_at, interval in readings:
                value = payload[metric]
                label, unit = specs[metric]
                previous = conn.execute(
                    "SELECT value,interval_seconds,julianday(observed_at) > julianday(?) AS newer "
                    "FROM observations WHERE source_id=? AND metric=? AND simulated=0 "
                    "AND julianday(observed_at) >= julianday(?) "
                    "ORDER BY julianday(observed_at) DESC,rowid DESC LIMIT 1",
                    (observed_at, source_id, metric, observed_at),
                ).fetchone()
                if previous and (previous['newer'] or (previous['value'] == value and previous['interval_seconds'] == interval)):
                    continue
                observation_id = new_id("obs")
                conn.execute(
                    "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated,interval_seconds) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (observation_id, source_id, metric, label, float(value), unit, location, observed_at, 'GOOD', 0, interval),
                )
                ids.append(observation_id)
                # Same-slot corrections remain available as evidence without retriggering the rule.
                if previous is None and self._observation_is_current({
                    "metric": metric, "observed_at": observed_at, "quality": "GOOD",
                    "source_status": "ONLINE", "simulated": False,
                }):
                    self._detect_event(conn, observation_id, actor)
            if "open-meteo-weather" in synced and payload.get('forecast'):
                conn.execute('INSERT INTO weather_forecasts(id,fetched_at,data_json) VALUES(?,?,?)', (new_id('forecast'), now, encode(payload['forecast'])))
            live = bool(synced)
            if not enabled:
                detail = "外部数据源均已停用"
            elif len(synced) == len(enabled):
                detail = "数据同步成功"
            elif live:
                detail = "部分数据已同步，其他数据保留上次结果"
            else:
                detail = "数据源不可用，保留上次数据"
            self._audit(conn, actor, "DATA_REFRESHED", "source", "open-meteo-air", {"live": live, "observations": len(ids), "detail": detail})
        return {"live": live, "detail": detail, "observations": [self.get_observation(item) for item in ids]}

    def investigate(
        self, event_id: str, actor: str, *, queued: bool = False, expected_plan_version: int | None = None,
    ) -> dict | None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.db.transaction() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if event is None:
                raise ServiceError("找不到该事件。", 404)
            if queued:
                job = conn.execute("SELECT status FROM investigation_queue WHERE event_id=?", (event_id,)).fetchone()
                if not job or job["status"] != "QUEUED":
                    return None
                if event["status"] != "OPEN":
                    conn.execute("UPDATE investigation_queue SET status='DONE',updated_at=? WHERE event_id=?", (now.isoformat(), event_id))
                    return None
            if event["status"] in {"RESOLVED", "SIMULATED_COMPLETE"}:
                raise ServiceError("已关闭事件不能重新调查。", 409)
            if event["status"] == "WAITING_FOR_DETAILS":
                raise ServiceError("市民资料仍待补充。", 409)
            if event["status"] == "NEEDS_REPAIR":
                raise ServiceError("请在原工单记录维修进展后复验。", 409)
            prior_version = conn.execute("SELECT COALESCE(MAX(version),0) FROM plans WHERE event_id=?", (event_id,)).fetchone()[0]
            if expected_plan_version is not None and expected_plan_version != prior_version:
                if expected_plan_version < prior_version and event["status"] == "PENDING_APPROVAL":
                    return self.get_event(event_id)
                raise ServiceError("事件方案已更新，请刷新详情后继续。", 409)
            investigation_id = new_id("inv")
            conn.execute(
                "INSERT INTO investigations(id,event_id,status,attempts,started_at,deadline) VALUES(?,?,?,?,?,?)",
                (investigation_id, event_id, "RUNNING", 1, now.isoformat(), (now + timedelta(seconds=30)).isoformat()),
            )
            self._audit(conn, actor, "INVESTIGATION_STARTED", "investigation", investigation_id, {"event_id": event_id})

            obs_rows = conn.execute(
                "SELECT o.*,s.name AS source_name,s.status AS source_status,s.enabled AS source_enabled FROM observations o "
                "JOIN sources s ON s.id=o.source_id "
                "WHERE o.metric IN ('china_aqi','european_aqi','pm2_5','wind_speed_10m','temperature_2m','traffic_slow_share','congestion_index','resource_occupancy','rain') "
                "AND o.observed_at >= ? "
                "ORDER BY o.simulated,julianday(o.observed_at) DESC,o.rowid DESC",
                ((now - timedelta(hours=6)).isoformat(),),
            ).fetchall() if event["category"] in INVESTIGATION_TOOLS else []
            settings = conn.execute(
                "SELECT allow_simulated_evidence FROM system_settings WHERE id='citysense'"
            ).fetchone()
            allow_simulated_evidence = bool(settings["allow_simulated_evidence"])
            latest = {}
            for row in obs_rows:
                if (
                    row["source_enabled"]
                    and (allow_simulated_evidence or not row["simulated"])
                    and self._same_area(event["location"], row["location"])
                    and self._observation_is_current(row, now)
                ):
                    latest.setdefault(row["metric"], row)
            evidence_specs = []
            source_metric = conn.execute(
                "SELECT o.*,s.name AS source_name,s.status AS source_status,s.enabled AS source_enabled FROM observations o "
                "JOIN sources s ON s.id=o.source_id WHERE o.id=?",
                (event["source_observation_id"],),
            ).fetchone() if event["source_observation_id"] else None
            trace = []
            trigger = "没有关联的触发观测。"
            current_trigger = False
            if event["source_observation_id"]:
                if not source_metric:
                    trigger = "原始触发记录缺失。"
                elif not source_metric["source_enabled"]:
                    trigger = "触发记录的来源已停用，本次未纳入证据。"
                elif source_metric["simulated"] and not allow_simulated_evidence:
                    trigger = "触发记录来自演练，本次策略已排除演练证据。"
                elif not self._same_area(event["location"], source_metric["location"]):
                    trigger = "触发记录与事件区域不符，本次未纳入证据。"
                else:
                    current_trigger = self._observation_is_current(source_metric, now)
                    if not current_trigger:
                        trigger = "已找到原始触发观测，当前已超出有效期或来源不可用。"
                    elif source_metric["simulated"]:
                        trigger = "规则命中演练观测，仅用于流程验证。"
                    else:
                        trigger = "规则命中当前观测，实际影响仍需核验。"
                    evidence_specs.append((source_metric, f"{source_metric['label']}为 {source_metric['value']:g}{source_metric['unit']}。{trigger}", 0.0))
                trace.append({"name": "核对触发记录", "available": bool(evidence_specs)})
            report = None
            if event["category"] == "CITIZEN_REPORT":
                report = conn.execute("SELECT * FROM reports WHERE event_id=?", (event_id,)).fetchone()
                if report:
                    source = conn.execute("SELECT * FROM sources WHERE id='citysense-citizen-reports'").fetchone()
                    evidence_specs.append((None, REPORT_EVIDENCE_SUMMARY, 0.0, source, f"report:{report['id']}", report["created_at"], 0))
                    supplement = conn.execute(
                        "SELECT id,details,request_kind,created_at FROM report_updates "
                        "WHERE report_id=? AND stage='INFO_RECEIVED' ORDER BY id DESC LIMIT 1", (report["id"],),
                    ).fetchone()
                    if supplement:
                        trace.append({"name": "读取市民补充资料", "available": True})
                        evidence_specs.append((
                            None, "该报修新增市民补充说明，仍待现场确认。", 0.0, source,
                            f"report-update:{supplement['id']}", supplement["created_at"], 0,
                        ))
                trigger = "已核对市民上报的受理记录，现场情况待确认。" if report else "未找到关联的市民报修记录。"
                trace.append({"name": "读取报修受理记录", "available": bool(report)})
                if self.service_stub and allow_simulated_evidence and report:
                    source = conn.execute("SELECT * FROM sources WHERE id='citysense-asset-fixture' AND enabled=1").fetchone()
                    location = supplement["details"] if supplement and supplement["request_kind"] == "LOCATION" else report["location"]
                    asset = next((item for item in COURSE_ASSETS
                                  if item["kind"] == report["issue_type"]
                                  and any(name in location for name in (*item["match"], item["id"]))), None)
                    trace.append({"name": "核对市政资产目录", "available": bool(source and asset)})
                    if source and asset:
                        evidence_specs.append((
                            None, f"候选资产 {asset['id']} · {asset['name']}。请核对现场位置。", 0.0,
                            source, asset["id"], report["created_at"], 1,
                        ))
            for name, metrics in INVESTIGATION_TOOLS.get(event["category"], ()):
                reading = next((latest[metric] for metric in metrics if metric in latest), None)
                trace.append({"name": name, "available": reading is not None})
                if reading:
                    evidence_specs.append((reading, f"同区背景观测：{reading['label']}为 {reading['value']:g}{reading['unit']}。其与事件的因果关系待核验。", 0.0))

            road_scenario = None
            if self.service_stub and allow_simulated_evidence and event["category"] == "TRAFFIC":
                permit = conn.execute("SELECT * FROM sources WHERE id='citysense-permit-fixture' AND enabled=1").fetchone()
                if permit and source_metric and source_metric["source_enabled"] and source_metric["simulated"]:
                    road = self._location_parts(event["location"])
                    road_scenario = COURSE_ROAD_SCENARIOS.get(road[-1]) if len(road) >= 3 else None
                trace.append({"name": "核对同路段施工与交通事件", "available": road_scenario is not None})
                if road_scenario:
                    reference, description, _ = road_scenario
                    evidence_specs.append((None, description, 0.0, permit, reference, source_metric["observed_at"], 1))

            evidence_ids = []
            scenario_evidence_id = None
            supporting_observations = {}
            for spec in evidence_specs:
                row, summary, confidence = spec[:3]
                if row:
                    source_id = row["source_id"]
                    source_ref = row["id"]
                    observed_at = row["observed_at"]
                    simulated = row["simulated"]
                else:
                    source = spec[3]
                    source_id = source["id"] if source else "citysense-citizen-reports"
                    source_ref = spec[4] if len(spec) > 4 else f"fixture:{new_id('ref')}"
                    observed_at = spec[5] if len(spec) > 5 else source["last_sync"]
                    simulated = spec[6] if len(spec) > 6 else 1
                evidence_id = new_id("evi")
                evidence_ids.append(evidence_id)
                if road_scenario and source_ref == road_scenario[0]:
                    scenario_evidence_id = evidence_id
                if row and row["id"] != event["source_observation_id"]:
                    supporting_observations[row["metric"]] = (row, evidence_id)
                conn.execute(
                    "INSERT INTO evidence(id,investigation_id,source_id,source_ref,summary,confidence,observed_at,simulated) VALUES(?,?,?,?,?,?,?,?)",
                    (evidence_id, investigation_id, source_id, source_ref, summary, confidence, observed_at, simulated),
                )

            version = prior_version + 1
            conn.execute("UPDATE plans SET status='SUPERSEDED' WHERE event_id=? AND status IN ('PENDING_APPROVAL','APPROVED')", (event_id,))
            plan_id = new_id("plan")
            title, action_list = self._plan_for_event(event, evidence_ids, report["issue_type"] if report else None)
            summary = self._plan_summary(event, evidence_specs, report["issue_type"] if report else None)
            risk = "HIGH" if event["severity"] == "HIGH" else "MEDIUM"
            hypotheses = cause_hypotheses(event["category"], source_metric if current_trigger else None, supporting_observations)
            if scenario_evidence_id:
                hypotheses.append({
                    "title": road_scenario[1], "evidence_id": scenario_evidence_id, "simulated": True,
                    "limit": "同路段的场景记录支持该调查方向。", "next_check": road_scenario[2],
                })
            assessment = {
                "trigger": trigger,
                "finding": (
                    "本次未取得可引用的记录，无法判断现场情况。" if not evidence_ids else
                    "现有记录可说明触发或受理经过，现场原因和影响范围仍待核实。"
                ),
                "missing_checks": [tool["name"] for tool in trace if not tool["available"]],
                "field_check": FIELD_CHECKS.get(event["category"], "核对现场情况和影响范围。"),
                "hypotheses": hypotheses,
            }
            conn.execute(
                "INSERT INTO plans(id,event_id,investigation_id,version,title,summary,risk_level,actions_json,evidence_ids_json,status,created_at,created_by) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (plan_id, event_id, investigation_id, version, title, summary, risk, encode(action_list), encode(evidence_ids), "PENDING_APPROVAL", now.isoformat(), actor),
            )
            conn.execute(
                "UPDATE investigations SET status='COMPLETED',completed_at=?,trace_json=?,assessment_json=? WHERE id=?",
                (utc_now(), encode(trace), encode(assessment), investigation_id),
            )
            conn.execute(
                "UPDATE investigation_queue SET status='DONE',attempts=attempts+?,updated_at=? WHERE event_id=?",
                (int(queued), utc_now(), event_id),
            )
            if event["severity"] == "HIGH" or not current_trigger or source_metric["simulated"]:
                if event["category"] == "CITIZEN_REPORT" and event["severity"] == "HIGH":
                    reason = URGENT_REPORT_REASON
                else:
                    reason = f"高影响事件，需人工核验。{trigger}" if event["severity"] == "HIGH" else f"{trigger}请人工核查。"
                self._escalate(conn, event_id, reason, utc_now())
                self._audit(conn, actor, "INVESTIGATION_ESCALATED", "event", event_id, {"reason": reason})
            if self.planning_enabled and event["category"] in CHECKS:
                conn.execute(
                    "INSERT INTO investigation_planning(investigation_id,status,created_at) VALUES(?,'QUEUED',?)",
                    (investigation_id, utc_now()),
                )
            conn.execute("UPDATE events SET status='PENDING_APPROVAL',updated_at=? WHERE id=?", (utc_now(), event_id))
            self._sync_report_status(conn, event_id, "PENDING_APPROVAL")
            self._audit(conn, actor, "PLAN_DRAFTED", "plan", plan_id, {"event_id": event_id, "version": version, "evidence_count": len(evidence_ids), "engine": "deterministic-demo"})
        return None if queued else self.get_event(event_id)

    def record_cause_verification(self, event_id: str, body: dict, actor: str, *, demo: bool) -> dict:
        outcome = body.get("outcome")
        source_type = body.get("source_type")
        if outcome not in ("CONFIRMED", "UNDETERMINED") or source_type not in ("FIELD", "OPERATOR_RECORD"):
            raise ServiceError("请选择核验结果与证据来源。")
        text = {}
        for key, minimum, maximum in (("cause", 0, 120), ("source_ref", 3, 120), ("explanation", 12, 500)):
            value = body.get(key, "")
            if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
                raise ServiceError("请填写有效的证据编号和核验说明。")
            text[key] = value.strip()
            if self._contains_sensitive_identifier(text[key]):
                raise ServiceError("核验记录请使用业务编号，避免填写联系方式或证件号码。")
        if outcome == "CONFIRMED" and len(text["cause"]) < 3:
            raise ServiceError("请填写明确的核实原因。")
        with self.db.transaction() as conn:
            investigation = conn.execute(
                "SELECT i.id,i.status,e.status AS event_status,o.simulated AS trigger_simulated "
                "FROM investigations i JOIN events e ON e.id=i.event_id "
                "LEFT JOIN observations o ON o.id=e.source_observation_id "
                "WHERE e.id=? ORDER BY i.started_at DESC,i.rowid DESC LIMIT 1", (event_id,),
            ).fetchone()
            if not investigation or investigation["id"] != body.get("investigation_id") or investigation["status"] != "COMPLETED":
                raise ServiceError("请刷新并选择最新的已完成调查。", 409)
            if investigation["event_status"] == "CANCELLED":
                raise ServiceError("已取消事件不能记录原因核验。", 409)
            verification_id = new_id("cause")
            exercise = bool(demo or investigation["trigger_simulated"])
            conn.execute(
                "INSERT INTO cause_verifications(id,investigation_id,outcome,cause,source_type,source_ref,explanation,exercise,actor,recorded_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (verification_id, investigation["id"], outcome, text["cause"] if outcome == "CONFIRMED" else "",
                 source_type, text["source_ref"], text["explanation"], int(exercise), actor, utc_now()),
            )
            self._audit(conn, actor, "CAUSE_VERIFICATION_RECORDED", "event", event_id, {
                "verification_id": verification_id, "investigation_id": investigation["id"],
                "outcome": outcome, "exercise": exercise,
            })
        return self.get_event(event_id)

    @staticmethod
    def _plan_for_event(event: sqlite3.Row, evidence_ids: list[str], issue_type: str | None = None) -> tuple[str, list[dict]]:
        if event["category"] == "CITIZEN_REPORT":
            targets = {
                "道路设施": "道路养护组",
                "环境卫生": "环卫服务组",
                "公共资源": "公共资源运营组",
                "照明设施": "市政照明组",
                "其他": "区级转派组",
            }
            return "报修现场核查并创建受理工单", [
                {"type": "CREATE_WORK_ORDER", "label": "创建待核验内部工单", "target": targets.get(issue_type, "区级转派组")},
            ]
        if event["category"] == "ENVIRONMENT":
            return "核验空气质量并准备社区提醒", [
                {"type": "CREATE_WORK_ORDER", "label": "创建内部环境巡查工单", "target": "徐汇区环境巡查组"},
                {"type": "DRAFT_CITIZEN_NOTICE", "label": "生成待审核社区提醒", "target": "徐汇区居民"},
            ]
        if event["category"] == "TRAFFIC":
            actions = [
                {"type": "CREATE_WORK_ORDER", "label": "创建交通巡查工单", "target": "徐汇区交通协调组"},
                {"type": "RUN_SIGNAL_SIM", "label": "运行信号配时模拟", "target": "演示仿真环境"},
            ]
            if event["metric"] == "traffic_slow_share":
                actions.append({"type": "DRAFT_CITIZEN_NOTICE", "label": "发布已核验的站内路况提醒", "target": "徐汇区居民"})
            return "核验拥堵原因并协调交通巡查", actions
        return "确认资源容量并安排分流建议", [
            {"type": "CREATE_WORK_ORDER", "label": "创建资源核查工单", "target": "公共资源运营组"},
            {"type": "DRAFT_CITIZEN_NOTICE", "label": "生成待审核替代服务点提示", "target": "周边市民"},
        ]

    @staticmethod
    def _plan_summary(event: sqlite3.Row, evidence_specs: list, issue_type: str | None = None) -> str:
        base = f"{event['location']}的{event['title']}由规则触发。"
        if event["category"] == "CITIZEN_REPORT":
            return f"{event['location']}收到市民提交的{issue_type or '公共设施'}报修。安排内部核查并创建待核验工单；提交内容未经过现场确认，处置回执不会自动视为问题已解决。"
        if event["category"] == "ENVIRONMENT":
            return base + "先核验同一区域 AQI 与观测时间，再决定是否建立巡查任务或发布提醒。未接入施工记录，候选原因不等于确认结论。所有动作都在本地模拟。"
        if event["category"] == "TRAFFIC":
            return base + "需补充真实事故、施工和相邻路段信息。建议由运营人员核实后再安排巡查；信号配时只在仿真环境试跑。"
        return base + "先确认资源点容量与可替代服务点，再由运营人员决定是否安排巡查和分流提示。备用容量当前没有真实数据源。"

    def decide_plan(self, event_id: str, plan_id: str, body: dict, actor: str) -> dict:
        decision = str(body.get("decision", "")).upper()
        note = str(body.get("note", "")).strip()
        try:
            expected_version = int(body.get("expected_version"))
        except (ValueError, TypeError):
            raise ServiceError("缺少方案版本号，请刷新详情后重试。", 409)
        if decision not in {"APPROVE", "REJECT", "MODIFY"}:
            raise ServiceError("无效的审批决定。")
        if decision == "REJECT" and len(note) < 3:
            raise ServiceError("驳回时请填写至少 3 个字符的原因。")
        modification = body.get("modification") or {}
        if decision == "MODIFY":
            title = str(modification.get("title", "")).strip()
            summary = str(modification.get("summary", "")).strip()
            if len(title) < 4 or len(summary) < 8:
                raise ServiceError("修改后的方案标题和说明过短。")
        with self.db.transaction() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            plan = conn.execute("SELECT * FROM plans WHERE id=? AND event_id=?", (plan_id, event_id)).fetchone()
            if event is None or plan is None:
                raise ServiceError("找不到该方案。", 404)
            latest = conn.execute("SELECT id,version FROM plans WHERE event_id=? ORDER BY version DESC LIMIT 1", (event_id,)).fetchone()
            if plan["version"] != expected_version or latest["id"] != plan_id:
                raise ServiceError("方案已更新，请重新查看后再审批。", 409)
            if plan["status"] != "PENDING_APPROVAL":
                raise ServiceError("该方案当前不在待审批状态。", 409)
            now = utc_now()
            approval_id = new_id("approval")
            if decision == "APPROVE":
                if actor.startswith("reviewer:") and plan["created_by"] == actor:
                    raise ServiceError("请由另一名审批员审核此版本。", 403)
                self._ensure_plan_tools_enabled(conn, plan)
                conn.execute("UPDATE plans SET status='APPROVED' WHERE id=?", (plan_id,))
                conn.execute("UPDATE events SET status='IN_PROGRESS',updated_at=? WHERE id=?", (now, event_id))
                self._sync_report_status(conn, event_id, "IN_PROGRESS")
            elif decision == "REJECT":
                conn.execute("UPDATE plans SET status='REJECTED' WHERE id=?", (plan_id,))
                conn.execute("UPDATE events SET status='OPEN',updated_at=? WHERE id=?", (now, event_id))
                self._sync_report_status(conn, event_id, "OPEN", stage="RETURNED")
            else:
                conn.execute("UPDATE plans SET status='SUPERSEDED' WHERE id=?", (plan_id,))
                new_plan_id = new_id("plan")
                version = plan["version"] + 1
                actions = modification.get("actions")
                if not isinstance(actions, list) or not actions:
                    actions = decode(plan["actions_json"], [])
                clean_actions = []
                allowed = {"CREATE_WORK_ORDER", "DRAFT_CITIZEN_NOTICE", "RUN_SIGNAL_SIM"}
                for action in actions[:4]:
                    if not isinstance(action, dict) or action.get("type") not in allowed:
                        raise ServiceError("方案含有不允许的动作类型。")
                    self._ensure_tool_enabled(conn, action["type"])
                    clean_actions.append({"type": action["type"], "label": str(action.get("label", "受控动作"))[:100], "target": str(action.get("target", "运营组"))[:100]})
                if not clean_actions:
                    raise ServiceError("至少保留一项受控动作。")
                conn.execute(
                    "INSERT INTO plans(id,event_id,investigation_id,version,title,summary,risk_level,actions_json,evidence_ids_json,status,created_at,created_by) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_plan_id, event_id, plan["investigation_id"], version, title[:120], summary[:1000], plan["risk_level"], encode(clean_actions), plan["evidence_ids_json"], "PENDING_APPROVAL", now, actor),
                )
                conn.execute("UPDATE events SET status='PENDING_APPROVAL',updated_at=? WHERE id=?", (now, event_id))
                self._sync_report_status(conn, event_id, "PENDING_APPROVAL")
            conn.execute(
                "INSERT INTO approvals(id,event_id,plan_id,plan_version,decision,approver,note,decided_at,plan_digest) VALUES(?,?,?,?,?,?,?,?,?)",
                (approval_id, event_id, plan_id, plan["version"], decision, actor, note, now, plan_digest(plan)),
            )
            self._audit(conn, actor, f"PLAN_{decision}", "plan", plan_id, {"event_id": event_id, "version": plan["version"], "note": note})
        return self.get_event(event_id)

    def _execution_evidence_issue(self, conn: sqlite3.Connection, event: sqlite3.Row, plan: sqlite3.Row) -> str | None:
        expected = set(decode(plan["evidence_ids_json"], []))
        evidence = conn.execute(
            "SELECT ev.id,ev.source_ref,ev.simulated AS evidence_simulated,"
            "s.name AS source_name,s.enabled,s.kind,s.status AS source_status,"
            "o.id AS observation_id,o.metric,o.value,o.observed_at,o.location,o.simulated,o.quality,o.source_id "
            "FROM evidence ev JOIN sources s ON s.id=ev.source_id "
            "LEFT JOIN observations o ON o.id=ev.source_ref AND o.source_id=ev.source_id WHERE ev.investigation_id=?",
            (plan["investigation_id"],),
        ).fetchall()
        records = [row for row in evidence if row["id"] in expected]
        if not records or {row["id"] for row in records} != expected:
            return "获批方案缺少可复验的证据。"
        allow_simulated = conn.execute(
            "SELECT allow_simulated_evidence FROM system_settings WHERE id='citysense'"
        ).fetchone()[0]
        now = datetime.now(timezone.utc)
        for row in records:
            if not row["enabled"]:
                return f"证据来源「{row['source_name']}」已停用。"
            if row["evidence_simulated"] and not allow_simulated:
                return "当前策略已停用模拟证据。"
            if row["observation_id"]:
                if not self._observation_is_current(row, now):
                    return f"证据来源「{row['source_name']}」的观测已过期或不可用。"
            elif row["kind"] != "fixture" and not (
                row["kind"] == "citizen" and conn.execute(
                    "SELECT 1 FROM reports r WHERE r.event_id=? AND ('report:'||r.id=? OR EXISTS ("
                    "SELECT 1 FROM report_updates u WHERE u.report_id=r.id AND u.stage='INFO_RECEIVED' "
                    "AND 'report-update:'||u.id=?))", (event["id"], row["source_ref"], row["source_ref"]),
                ).fetchone()
            ):
                return "引用的原始记录已无法核对。"
        trigger_id = event["source_observation_id"]
        if trigger_id:
            trigger = next((row for row in records if row["observation_id"] == trigger_id), None)
            if not trigger:
                return "获批方案缺少触发事件的观测记录。"
            rule = self._rule_for_metric(conn, trigger["metric"])
            newest = conn.execute(
                "SELECT o.*,s.status AS source_status FROM observations o JOIN sources s ON s.id=o.source_id "
                "WHERE o.source_id=? AND o.metric=? AND o.location=? AND o.simulated=? "
                "ORDER BY julianday(o.observed_at) DESC,o.rowid DESC LIMIT 1",
                (trigger["source_id"], trigger["metric"], trigger["location"], trigger["simulated"]),
            ).fetchone()
            if not rule or (newest and self._observation_is_current(newest, now) and newest["value"] <= rule["threshold"]):
                return "当前规则或最新观测已改变原方案的触发条件。"
        return None

    def execute_approved_plan(
        self, event_id: str, body: dict, actor: str, *, staff_approved: bool = False, course_mode: bool = False,
    ) -> dict:
        plan_id = str(body.get("plan_id", ""))
        try:
            expected_version = int(body.get("expected_version"))
        except (ValueError, TypeError):
            raise ServiceError("缺少方案版本号，请刷新后重试。", 409)
        with self.db.transaction() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            plan = conn.execute("SELECT * FROM plans WHERE id=? AND event_id=?", (plan_id, event_id)).fetchone()
            if event is None or plan is None:
                raise ServiceError("找不到获批方案。", 404)
            if plan["version"] != expected_version:
                raise ServiceError("方案版本已更新，请刷新后重试。", 409)
            existing = conn.execute("SELECT * FROM actions WHERE plan_id=? ORDER BY created_at", (plan_id,)).fetchall()
            if existing:
                return {"actions": [self._action(as_dict(item)) for item in existing], "event": self.get_event(event_id), "idempotent_replay": True}
            if plan["status"] != "APPROVED":
                raise ServiceError("只有当前版本已批准的方案才能执行。", 409)
            approval = conn.execute(
                "SELECT approver,plan_digest FROM approvals WHERE plan_id=? AND plan_version=? AND decision='APPROVE' "
                "AND julianday(decided_at)>=julianday('now','-1 day')",
                (plan_id, expected_version),
            ).fetchone()
            if approval is None:
                raise ServiceError("方案批准已失效，请重新调查并审批新版本。", 409)
            if staff_approved and (not approval["plan_digest"] or not approval["approver"].startswith("reviewer:")):
                raise ServiceError("请由审批员重新审批新版本。", 409)
            if approval["plan_digest"] and not hmac.compare_digest(approval["plan_digest"], plan_digest(plan)):
                raise ServiceError("方案内容与审批记录不符，请生成新版本。", 409)
            latest = conn.execute("SELECT id FROM plans WHERE event_id=? ORDER BY version DESC LIMIT 1", (event_id,)).fetchone()
            if latest["id"] != plan_id:
                raise ServiceError("旧方案版本不能执行。", 409)
            actions = decode(plan["actions_json"], [])
            for item in actions:
                self._ensure_tool_enabled(conn, item["type"])
            blocked = self._execution_evidence_issue(conn, event, plan)
            if blocked:
                now = utc_now()
                conn.execute("UPDATE plans SET status='SUPERSEDED' WHERE id=?", (plan_id,))
                conn.execute("UPDATE events SET status='OPEN',updated_at=? WHERE id=?", (now, event_id))
                self._sync_report_status(conn, event_id, "OPEN", stage="EVIDENCE_CHANGED")
                self._escalate(conn, event_id, f"{blocked}请重新调查并提交审批。", now)
                self._audit(conn, actor, "PLAN_EXECUTION_BLOCKED", "plan", plan_id, {"event_id": event_id, "reason": blocked})
            else:
                result_actions = self._execute_plan_actions(conn, event, plan, actions, actor, course_mode=course_mode)
        if blocked:
            raise ServiceError(f"{blocked}方案已失效，请重新调查和审批。", 409)
        return {"actions": result_actions, "event": self.get_event(event_id), "idempotent_replay": False}

    def _execute_plan_actions(
        self, conn: sqlite3.Connection, event: sqlite3.Row, plan: sqlite3.Row, actions: list[dict], actor: str,
        *, course_mode: bool,
    ) -> list[dict]:
        event_id, plan_id, expected_version = event["id"], plan["id"], plan["version"]
        now = utc_now()
        publication = conn.execute(
                "SELECT o.*,s.status AS source_status FROM observations o JOIN sources s ON s.id=o.source_id "
                "WHERE o.id=? AND s.enabled=1 AND ("
                "(o.simulated=0 AND o.metric IN ('china_aqi','traffic_slow_share')) OR "
                "(? AND o.simulated=1 AND o.metric IN ('european_aqi','resource_occupancy')))",
                (event["source_observation_id"], course_mode and self.service_stub),
        ).fetchone()
        publishable = publication is not None and self._observation_is_current(publication)
        for index, item in enumerate(actions):
            key = f"{event_id}:{plan_id}:v{expected_version}:{index}:{item['type']}"
            action_id = new_id("action")
            receipt = {
                "mode": "SIMULATED",
                "message": "演示动作已记录；未向真实市政系统发送请求。",
                "target": item["target"],
                "reference": f"SIM-{secrets.token_hex(3).upper()}",
            }
            if item["type"] == "CREATE_WORK_ORDER":
                receipt["mode"] = "INTERNAL"
                receipt["message"] = "内部工单已保存，等待现场核验。"
                if self.service_stub:
                    receipt["external_work_order"] = {
                        "reference": f"STUB-XH-{action_id.removeprefix('action-').upper()}",
                        "status": "ACCEPTED", "updated_at": now,
                    }
            if item["type"] == "DRAFT_CITIZEN_NOTICE" and publishable:
                receipt["mode"] = "IN_APP"
                receipt["message"] = "已发布站内提醒。"
            if item["type"] == "RUN_SIGNAL_SIM":
                receipt["message"] = "已比较两组配时的排队时间。"
                receipt["simulation"] = simulate_signal()
            conn.execute(
                "INSERT INTO actions(id,event_id,plan_id,plan_version,action_type,idempotency_key,status,receipt_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (action_id, event_id, plan_id, expected_version, item["type"], key, "SIMULATED_SUCCESS", encode(receipt), now),
            )
            if item["type"] == "CREATE_WORK_ORDER":
                conn.execute(
                    "INSERT INTO work_orders(id,event_id,action_id,assigned_team,status,created_at,updated_at) "
                    "VALUES(?,?,?,?,'AWAITING_VERIFICATION',?,?)",
                    (new_id("wo"), event_id, action_id, item["target"], now, now),
                )
            if item["type"] == "DRAFT_CITIZEN_NOTICE" and publishable:
                if not conn.execute("SELECT 1 FROM published_notices WHERE event_id=?", (event_id,)).fetchone():
                    conn.execute(
                        "INSERT INTO published_notices(action_id,event_id,observation_id,published_at) VALUES(?,?,?,?)",
                        (action_id, event_id, publication["id"], now),
                    )
        conn.execute("UPDATE events SET status='SIMULATED_COMPLETE',updated_at=? WHERE id=?", (now, event_id))
        self._sync_report_status(conn, event_id, "SIMULATED_COMPLETE")
        self._audit(conn, actor, "APPROVED_ACTIONS_EXECUTED", "plan", plan_id, {
            "event_id": event_id, "version": expected_version, "actions": len(actions),
        })
        rows = conn.execute("SELECT * FROM actions WHERE plan_id=? ORDER BY created_at", (plan_id,)).fetchall()
        return [self._action(as_dict(item)) for item in rows]

    def close_event(self, event_id: str, body: dict, actor: str) -> dict:
        note = str(body.get("note", "")).strip()
        if len(note) < 8 or len(note) > 500:
            raise ServiceError("请填写 8 至 500 个字符的现场核验说明。")
        with self.db.transaction() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if event is None:
                raise ServiceError("找不到该事件。", 404)
            if event["status"] != "SIMULATED_COMPLETE":
                raise ServiceError("只有模拟动作已完成、等待现场核验的事件才能结案。", 409)
            actions = conn.execute(
                "SELECT COUNT(*) AS count FROM actions WHERE event_id=? AND status='SIMULATED_SUCCESS'",
                (event_id,),
            ).fetchone()["count"]
            if not actions:
                raise ServiceError("没有可核验的模拟动作回执。", 409)
            now = utc_now()
            conn.execute("UPDATE events SET status='RESOLVED',updated_at=? WHERE id=?", (now, event_id))
            conn.execute("UPDATE work_orders SET status='RESOLVED',updated_at=? WHERE event_id=?", (now, event_id))
            receipts = conn.execute(
                "SELECT id,receipt_json FROM actions WHERE event_id=? AND action_type='CREATE_WORK_ORDER'", (event_id,),
            ).fetchall()
            for item in receipts:
                receipt = decode(item["receipt_json"], {})
                if receipt.get("external_work_order"):
                    receipt["external_work_order"].update(status="CLOSED", updated_at=now)
                    conn.execute("UPDATE actions SET receipt_json=? WHERE id=?", (encode(receipt), item["id"]))
            self._sync_report_status(conn, event_id, "RESOLVED", details=note)
            self._audit(conn, actor, "EVENT_CLOSED_AFTER_FIELD_VERIFICATION", "event", event_id, {"note": note})
        return self.get_event(event_id)

    def update_source(self, source_id: str, body: dict, actor: str) -> dict:
        if source_id == "citysense-citizen-reports":
            raise ServiceError("市民报修记录不是可停用的数据适配器。", 409)
        enabled = body.get("enabled")
        if type(enabled) is not bool:
            raise ServiceError("数据源启用状态必须是布尔值。")
        reason = self._validated_reason(body)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到该数据源。", 404)
            previous = bool(row["enabled"])
            if previous != enabled:
                conn.execute("UPDATE sources SET enabled=? WHERE id=?", (1 if enabled else 0, source_id))
                version = self._record_configuration_change(
                    conn, actor, "source", source_id, previous, enabled, reason
                )
            else:
                version = conn.execute(
                    "SELECT config_version FROM system_settings WHERE id='citysense'"
                ).fetchone()["config_version"]
            result = self._source(as_dict(conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()))
        result["config_version"] = version
        return result

    def update_tool(self, tool_id: str, body: dict, actor: str) -> dict:
        enabled = body.get("enabled")
        if type(enabled) is not bool:
            raise ServiceError("工具启用状态必须是布尔值。")
        reason = self._validated_reason(body)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM action_tools WHERE id=?", (tool_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到该动作工具。", 404)
            previous = bool(row["enabled"])
            if previous != enabled:
                conn.execute("UPDATE action_tools SET enabled=? WHERE id=?", (1 if enabled else 0, tool_id))
                version = self._record_configuration_change(
                    conn, actor, "tool", tool_id, previous, enabled, reason
                )
            else:
                version = conn.execute(
                    "SELECT config_version FROM system_settings WHERE id='citysense'"
                ).fetchone()["config_version"]
            result = self._tool(as_dict(conn.execute("SELECT * FROM action_tools WHERE id=?", (tool_id,)).fetchone()))
        result["config_version"] = version
        return result

    def update_strategy(self, body: dict, actor: str) -> dict:
        allow_simulated = body.get("allow_simulated_evidence")
        if type(allow_simulated) is not bool:
            raise ServiceError("模拟数据策略必须是布尔值。")
        reason = self._validated_reason(body)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM system_settings WHERE id='citysense'"
            ).fetchone()
            previous = bool(row["allow_simulated_evidence"])
            if previous != allow_simulated:
                conn.execute(
                    "UPDATE system_settings SET allow_simulated_evidence=?,updated_at=?,updated_by=? WHERE id='citysense'",
                    (1 if allow_simulated else 0, utc_now(), actor),
                )
                version = self._record_configuration_change(
                    conn, actor, "strategy", "allow_simulated_evidence", previous, allow_simulated, reason
                )
            else:
                version = row["config_version"]
        return {
            "allow_simulated_evidence": allow_simulated,
            "human_approval_required": True,
            "config_version": version,
        }

    def update_rule(self, rule_id: str, body: dict, actor: str) -> dict:
        reason = str(body.get("reason", "管理员更新检测规则")).strip()
        if "reason" in body:
            reason = self._validated_reason(body)
        if "enabled" in body and type(body["enabled"]) is not bool:
            raise ServiceError("规则启用状态必须是布尔值。")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
            if row is None:
                raise ServiceError("找不到该规则。", 404)
            threshold = row["threshold"]
            if "threshold" in body:
                try:
                    threshold = float(body["threshold"])
                except (ValueError, TypeError):
                    raise ServiceError("阈值必须是数字。")
                if not math.isfinite(threshold) or threshold < 0 or threshold > 500:
                    raise ServiceError("阈值必须在 0 至 500 之间。")
            enabled = body.get("enabled", bool(row["enabled"]))
            previous = {"threshold": row["threshold"], "enabled": bool(row["enabled"])}
            current = {"threshold": threshold, "enabled": enabled}
            conn.execute("UPDATE rules SET threshold=?,enabled=? WHERE id=?", (threshold, 1 if enabled else 0, rule_id))
            if previous != current:
                version = self._record_configuration_change(conn, actor, "rule", rule_id, previous, current, reason)
                self._audit(conn, actor, "RULE_UPDATED", "rule", rule_id, {"threshold": threshold, "enabled": enabled, "reason": reason, "version": version})
            else:
                version = conn.execute("SELECT config_version FROM system_settings WHERE id='citysense'").fetchone()["config_version"]
            result = self._rule(as_dict(conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()))
        result["config_version"] = version
        return result

    def list_audits(self, limit: int = 80) -> list[dict]:
        with self.db.reader() as conn:
            rows = conn.execute("SELECT * FROM audits ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
        result = []
        for row in rows:
            item = as_dict(row)
            item["details"] = decode(item.pop("details_json"), {})
            result.append(item)
        return result

    def list_reports(self, limit: int = 50) -> list[dict]:
        with self.db.reader() as conn:
            rows = conn.execute(
                "SELECT r.id,r.event_id,r.issue_type,r.description,r.location,r.created_at,"
                "e.status AS event_status,e.updated_at FROM reports r "
                "JOIN events e ON e.id=r.event_id ORDER BY r.created_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        result = []
        for row in rows:
            item = as_dict(row)
            item["status"] = self._report_status_for_event(item.pop("event_status"))
            result.append(item)
        return result

    @staticmethod
    def _source(row: dict | None) -> dict | None:
        if row is None:
            return None
        row["enabled"] = bool(row["enabled"])
        row["simulated"] = bool(row["simulated"])
        return row

    @staticmethod
    def _tool(row: dict | None) -> dict | None:
        if row is None:
            return None
        row["enabled"] = bool(row["enabled"])
        return row

    @staticmethod
    def _rule(row: dict | None) -> dict | None:
        if row is None:
            return None
        row["enabled"] = bool(row["enabled"])
        return row

    @staticmethod
    def _observation(row: dict | None) -> dict | None:
        if row is None:
            return None
        row["simulated"] = bool(row["simulated"])
        if row.get('metric') == 'weather_code':
            row['description'] = weather_description(row['value'])
        elif row.get('metric') == 'european_aqi':
            row['aqi_category'] = european_aqi_description(row['value'])
        elif row.get('metric') == 'china_aqi':
            row['aqi_category'] = china_aqi_category(row['value'])
        return row

    @staticmethod
    def _event(row: dict | None) -> dict | None:
        return row

    @staticmethod
    def _investigation(row: dict | None) -> dict | None:
        if row:
            row["trace"] = decode(row.pop("trace_json", None), [])
            row["assessment"] = decode(row.pop("assessment_json", None), {})
        return row

    @staticmethod
    def _evidence(row: dict | None) -> dict | None:
        if row:
            row["simulated"] = bool(row["simulated"])
        return row

    @staticmethod
    def _plan(row: dict | None) -> dict | None:
        if row:
            row["actions"] = decode(row.pop("actions_json"), [])
            row["evidence_ids"] = decode(row.pop("evidence_ids_json"), [])
        return row

    @staticmethod
    def _approval(row: dict | None) -> dict | None:
        return row

    @staticmethod
    def _action(row: dict | None) -> dict | None:
        if row:
            row["receipt"] = decode(row.pop("receipt_json"), {})
        return row
