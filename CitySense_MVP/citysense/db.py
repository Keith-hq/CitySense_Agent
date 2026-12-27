from __future__ import annotations

import hmac
import json
import os
import secrets
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .staff_auth import SCHEMA as STAFF_SCHEMA, migrate_accounts


REPORT_REGION = "上海 · 徐汇区"
REPORT_EVENT_SUMMARY = "已收到市民报修。报修详情仅供运营处理。"
REPORT_EVIDENCE_SUMMARY = "市民提交的报修记录，尚待现场核验。"
COURSE_TRAFFIC_SOURCE_DETAIL = "控制课程市民端路况、运营模拟观测和对应的调查证据。"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def minutes_ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value: str | None, fallback: Any = None) -> Any:
    if value is None:
        return fallback
    return json.loads(value)


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    simulated INTEGER NOT NULL DEFAULT 0,
    last_sync TEXT,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS action_tools (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS system_settings (
    id TEXT PRIMARY KEY,
    config_version INTEGER NOT NULL DEFAULT 1,
    allow_simulated_evidence INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '系统'
);
CREATE TABLE IF NOT EXISTS configuration_changes (
    id TEXT PRIMARY KEY,
    config_version INTEGER NOT NULL,
    category TEXT NOT NULL,
    item_id TEXT NOT NULL,
    previous_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS configuration_changes_version ON configuration_changes(config_version DESC);
CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    metric TEXT NOT NULL UNIQUE,
    operator TEXT NOT NULL,
    threshold REAL NOT NULL,
    unit TEXT NOT NULL,
    severity TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    label TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    location TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    interval_seconds INTEGER,
    quality TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(source_id) REFERENCES sources(id)
);
CREATE INDEX IF NOT EXISTS observations_metric_time ON observations(metric, observed_at DESC);
CREATE INDEX IF NOT EXISTS observations_latest_rank ON observations(metric,simulated,julianday(observed_at) DESC);
CREATE TABLE IF NOT EXISTS observation_metrics (metric TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS record_observation_metric AFTER INSERT ON observations
BEGIN
    INSERT OR IGNORE INTO observation_metrics(metric) VALUES(NEW.metric);
END;
CREATE INDEX IF NOT EXISTS observations_live_source_time
    ON observations(source_id, metric, julianday(observed_at) DESC) WHERE simulated=0;
CREATE TABLE IF NOT EXISTS weather_forecasts (
    id TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    location TEXT NOT NULL,
    summary TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source_observation_id TEXT,
    FOREIGN KEY(source_observation_id) REFERENCES observations(id)
);
CREATE INDEX IF NOT EXISTS events_status_time ON events(status, detected_at DESC);
CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    deadline TEXT,
    error TEXT,
    assessment_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(event_id) REFERENCES events(id)
);
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    summary TEXT NOT NULL,
    confidence REAL NOT NULL,
    observed_at TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(investigation_id) REFERENCES investigations(id),
    FOREIGN KEY(source_id) REFERENCES sources(id)
);
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    investigation_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(investigation_id) REFERENCES investigations(id),
    UNIQUE(event_id, version)
);
CREATE INDEX IF NOT EXISTS plans_event_version ON plans(event_id, version DESC);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    decision TEXT NOT NULL,
    approver TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(plan_id) REFERENCES plans(id)
);
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(plan_id) REFERENCES plans(id)
);
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    tracking_digest TEXT NOT NULL UNIQUE,
    legacy_tracking_digest TEXT,
    issue_type TEXT NOT NULL,
    description TEXT NOT NULL,
    location TEXT NOT NULL,
    contact TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    idempotency_digest TEXT NOT NULL UNIQUE,
    request_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    owner_username TEXT REFERENCES staff_accounts(username),
    FOREIGN KEY(event_id) REFERENCES events(id)
);
CREATE INDEX IF NOT EXISTS reports_by_event ON reports(event_id);
CREATE TABLE IF NOT EXISTS report_updates (
    id INTEGER PRIMARY KEY,
    report_id TEXT NOT NULL REFERENCES reports(id),
    stage TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    request_kind TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS report_updates_by_report ON report_updates(report_id, id);
CREATE TABLE IF NOT EXISTS investigation_queue (
    event_id TEXT PRIMARY KEY REFERENCES events(id),
    status TEXT NOT NULL CHECK(status IN ('QUEUED','DONE','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS investigation_queue_ready ON investigation_queue(status, updated_at);
CREATE TABLE IF NOT EXISTS investigation_planning (
    investigation_id TEXT PRIMARY KEY REFERENCES investigations(id),
    status TEXT NOT NULL CHECK(status IN ('QUEUED','RUNNING','DONE')),
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS investigation_planning_ready ON investigation_planning(status, created_at);
CREATE TABLE IF NOT EXISTS cause_verifications (
    id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(id),
    outcome TEXT NOT NULL CHECK(outcome IN ('CONFIRMED','UNDETERMINED')),
    cause TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    explanation TEXT NOT NULL,
    exercise INTEGER NOT NULL CHECK(exercise IN (0,1)),
    actor TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cause_verifications_investigation ON cause_verifications(investigation_id, recorded_at);
CREATE TABLE IF NOT EXISTS event_escalations (
    event_id TEXT PRIMARY KEY REFERENCES events(id),
    reason TEXT NOT NULL,
    assigned_to TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_orders (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(id),
    action_id TEXT NOT NULL UNIQUE REFERENCES actions(id),
    assigned_team TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('AWAITING_VERIFICATION','RESOLVED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS work_orders_event ON work_orders(event_id, created_at);
CREATE TABLE IF NOT EXISTS published_notices (
    action_id TEXT PRIMARY KEY REFERENCES actions(id),
    event_id TEXT NOT NULL REFERENCES events(id),
    observation_id TEXT NOT NULL REFERENCES observations(id),
    published_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_key_metadata (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    key_check TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audits (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audits_time ON audits(created_at DESC);
"""


class Database:
    def __init__(self, path: str | Path | None = None):
        resolved = Path(path or os.environ.get("CITYSENSE_DB_PATH", "instance/city_sense.sqlite3"))
        self.path = resolved.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.reader() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA + STAFF_SCHEMA)
        report_key_migrated = False
        with self.transaction() as connection:
            migrate_accounts(connection)
            report_columns = {row['name'] for row in connection.execute('PRAGMA table_info(reports)')}
            if 'owner_username' not in report_columns:
                connection.execute("ALTER TABLE reports ADD COLUMN owner_username TEXT REFERENCES staff_accounts(username)")
            source_columns = {row['name'] for row in connection.execute('PRAGMA table_info(sources)')}
            if 'enabled' not in source_columns:
                connection.execute('ALTER TABLE sources ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1')
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(observations)')}
            if 'interval_seconds' not in columns:
                connection.execute('ALTER TABLE observations ADD COLUMN interval_seconds INTEGER')
            investigation_columns = {row['name'] for row in connection.execute('PRAGMA table_info(investigations)')}
            if 'trace_json' not in investigation_columns:
                connection.execute("ALTER TABLE investigations ADD COLUMN trace_json TEXT NOT NULL DEFAULT '[]'")
            if 'assessment_json' not in investigation_columns:
                connection.execute("ALTER TABLE investigations ADD COLUMN assessment_json TEXT NOT NULL DEFAULT '{}'")
            approval_columns = {row['name'] for row in connection.execute('PRAGMA table_info(approvals)')}
            if 'plan_digest' not in approval_columns:
                connection.execute("ALTER TABLE approvals ADD COLUMN plan_digest TEXT")
            plan_columns = {row['name'] for row in connection.execute('PRAGMA table_info(plans)')}
            if 'created_by' not in plan_columns:
                connection.execute("ALTER TABLE plans ADD COLUMN created_by TEXT NOT NULL DEFAULT '系统'")
            report_key_migrated = self._initialize_report_privacy(connection)
            self._seed(connection)
            connection.execute(
                "UPDATE sources SET detail=? WHERE id='citysense-mock-traffic' AND detail='模拟交通指数，仅用于课程演示'",
                (COURSE_TRAFFIC_SOURCE_DETAIL,),
            )
            connection.executemany(
                "INSERT OR IGNORE INTO sources(id,name,kind,status,simulated,detail) VALUES(?,?,?,?,1,?)",
                [
                    ("citysense-mock-environment", "环境监测模拟源", "mock", "ONLINE", "按本地时段生成噪声和河道观测"),
                    ("citysense-asset-fixture", "市政资产目录样例", "fixture", "ONLINE", "课程样例资产和管理辖区"),
                ],
            )
            connection.execute(
                "INSERT OR IGNORE INTO observation_metrics SELECT DISTINCT metric FROM observations "
                "WHERE NOT EXISTS (SELECT 1 FROM observation_metrics)"
            )
            connection.execute(
                "INSERT OR IGNORE INTO investigation_queue(event_id,status,updated_at) "
                "SELECT e.id,'QUEUED',e.updated_at FROM events e WHERE e.status='OPEN' "
                "AND e.id NOT IN ('evt-traffic-2402','evt-resource-2403') "
                "AND NOT EXISTS (SELECT 1 FROM investigations i WHERE i.event_id=e.id)"
            )
            connection.execute(
                "INSERT OR IGNORE INTO sources(id,name,kind,status,simulated,detail) VALUES(?,?,?,?,?,?)",
                ("shanghai-air", "上海市生态环境局 · 徐汇区空气质量", "external", "FALLBACK", 0, "等待同步官方分区实时报"),
            )
            connection.execute(
                "INSERT OR IGNORE INTO rules(id,name,metric,operator,threshold,unit,severity,enabled,description) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("rule-shanghai-aqi", "徐汇区空气质量偏高", "china_aqi", ">", 100, "AQI", "HIGH", 1,
                 "上海生态环境局徐汇区空气质量实时报高于阈值时创建事件"),
            )
            connection.execute(
                "INSERT OR IGNORE INTO sources(id,name,kind,status,simulated,detail) VALUES(?,?,?,?,?,?)",
                ("amap-traffic", "高德 · 徐家汇周边路况", "external", "FALLBACK", 0, "等待高德路况接口采集"),
            )
            connection.execute(
                "INSERT OR IGNORE INTO rules(id,name,metric,operator,threshold,unit,severity,enabled,description) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("rule-amap-traffic", "徐家汇路段通行缓慢", "traffic_slow_share", ">", 40, "%", "MEDIUM", 1,
                 "当高德返回的有效路段中通行较慢或拥堵路段的占比超过阈值时创建事件"),
            )
            now = utc_now()
            connection.execute(
                "INSERT OR IGNORE INTO system_settings(id,config_version,allow_simulated_evidence,updated_at,updated_by) VALUES(?,?,?,?,?)",
                ("citysense", 1, 1, now, "系统"),
            )
            tools = [
                ("CREATE_WORK_ORDER", "创建内部工单", 1, "在 CitySense 保存可跟踪的内部工单"),
                ("DRAFT_CITIZEN_NOTICE", "起草市民提醒", 1, "仅记录本地模拟回执"),
                ("RUN_SIGNAL_SIM", "运行信号仿真", 1, "仅记录本地模拟回执"),
            ]
            connection.executemany(
                "INSERT OR IGNORE INTO action_tools(id,name,enabled,detail) VALUES(?,?,?,?)",
                tools,
            )
            connection.execute(
                "UPDATE action_tools SET detail='在 CitySense 保存可跟踪的内部工单' WHERE id='CREATE_WORK_ORDER'"
            )
            connection.execute(
                "INSERT OR IGNORE INTO sources(id,name,kind,status,simulated,last_sync,detail) VALUES(?,?,?,?,?,?,?)",
                ("citysense-citizen-reports", "市民报修记录", "citizen", "ONLINE", 0, utc_now(), "市民提交内容，未经现场核验"),
            )
            connection.execute(
                "UPDATE sources SET simulated=0,detail='市民提交内容，未经现场核验' WHERE id='citysense-citizen-reports'"
            )
            connection.execute(
                "UPDATE evidence SET summary=? WHERE id='evi-seed-permit' AND summary=?",
                (
                    "静态演示许可样例没有道路坐标和事件发生时间，不能确认与本事件有关。",
                    "演示许可源包含附近道路施工样例，需运营人员核验其真实性。",
                ),
            )
            connection.execute(
                "UPDATE plans SET summary=? WHERE id='plan-seed-aqi-v1' AND summary=?",
                (
                    "先由运营人员核验 AQI 和观测时间。当前未接入可验证的施工记录；确认影响后才决定是否创建内部巡查工单或发布提醒。所有证据均为演示数据。",
                    "先由运营人员核验 AQI 与道路施工信息；确认后可创建内部巡查工单，并由值班人员决定是否发布提醒。当前证据均为演示数据。",
                ),
            )
            connection.execute(
                """
                UPDATE reports
                SET status = CASE (
                    SELECT status FROM events WHERE events.id=reports.event_id
                )
                    WHEN 'PENDING_APPROVAL' THEN 'UNDER_REVIEW'
                    WHEN 'IN_PROGRESS' THEN 'IN_PROGRESS'
                    WHEN 'SIMULATED_COMPLETE' THEN 'IN_PROGRESS'
                    WHEN 'RESOLVED' THEN 'RESOLVED'
                    WHEN 'CANCELLED' THEN 'CANCELLED'
                    WHEN 'OPEN' THEN CASE
                        WHEN (SELECT p.status FROM plans p WHERE p.event_id=reports.event_id
                              ORDER BY p.version DESC LIMIT 1) IN ('REJECTED','SUPERSEDED') THEN 'RETURNED'
                        ELSE 'RECEIVED'
                    END
                    ELSE 'RECEIVED'
                END
                WHERE EXISTS (SELECT 1 FROM events WHERE events.id=reports.event_id)
                AND NOT EXISTS (SELECT 1 FROM report_updates WHERE report_id=reports.id)
                """
            )
        if report_key_migrated:
            with self.reader() as connection:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.execute("VACUUM")

    def report_digest(self, purpose: str, value: str) -> str:
        return hmac.digest(self._report_key, f"{purpose}:{value}".encode("utf-8"), "sha256").hex()

    def report_tracking_code(self, idempotency_digest: str) -> str:
        return "CS-" + self.report_digest("report-code", idempotency_digest)[:48].upper()

    def _load_report_key(self, existing_check: sqlite3.Row | None) -> bytes:
        configured = os.environ.get("CITYSENSE_REPORT_KEY")
        if configured is not None:
            value = configured
        else:
            key_path = self.path.with_name(self.path.name + ".report-key")
            try:
                value = key_path.read_text(encoding="ascii")
            except FileNotFoundError:
                if existing_check:
                    raise RuntimeError("CitySense report key is missing. Restore the original key before starting.") from None
                value = secrets.token_hex(32)
                # The SQLite writer lock serializes key initialization for this database.
                with tempfile.NamedTemporaryFile(dir=key_path.parent, delete=False) as pending:
                    pending_path = Path(pending.name)
                    pending.write(value.encode("ascii"))
                try:
                    pending_path.replace(key_path)
                finally:
                    pending_path.unlink(missing_ok=True)
        try:
            key = bytes.fromhex(value)
        except ValueError:
            raise RuntimeError("CitySense report key must contain 32 bytes encoded as hexadecimal.") from None
        if len(key) != 32:
            raise RuntimeError("CitySense report key must contain 32 bytes encoded as hexadecimal.")
        return key

    def _initialize_report_privacy(self, connection: sqlite3.Connection) -> bool:
        existing = connection.execute("SELECT key_check FROM report_key_metadata WHERE id=1").fetchone()
        self._report_key = self._load_report_key(existing)
        key_check = self.report_digest("key-check", "citysense")
        if existing and not hmac.compare_digest(existing["key_check"], key_check):
            raise RuntimeError("CitySense report key does not match this database.")

        columns = {row["name"] for row in connection.execute("PRAGMA table_info(reports)")}
        migrated = False
        legacy_tracking_column = "tracking_code" in columns
        if legacy_tracking_column:
            migrated = True
            connection.execute("PRAGMA secure_delete = ON")
            connection.execute("ALTER TABLE reports RENAME COLUMN tracking_code TO tracking_digest")
            connection.execute("ALTER TABLE reports RENAME COLUMN idempotency_key TO idempotency_digest")
            connection.execute("ALTER TABLE reports ADD COLUMN legacy_tracking_digest TEXT")
            connection.execute("ALTER TABLE reports ADD COLUMN request_digest TEXT NOT NULL DEFAULT ''")
        elif "request_digest" not in columns:
            migrated = True
            connection.execute("ALTER TABLE reports ADD COLUMN request_digest TEXT NOT NULL DEFAULT ''")

        if migrated:
            connection.execute("PRAGMA secure_delete = ON")
            for row in connection.execute(
                "SELECT id,tracking_digest,legacy_tracking_digest,idempotency_digest,issue_type,description,location "
                "FROM reports"
            ).fetchall():
                request_digest = self.report_digest(
                    "report-payload",
                    encode({"issue_type": row["issue_type"], "description": row["description"], "location": row["location"]}),
                )
                legacy_digest = row["legacy_tracking_digest"]
                tracking_digest = row["tracking_digest"]
                if legacy_tracking_column:
                    request_key_digest = self.report_digest("submission", row["idempotency_digest"])
                    legacy_digest = self.report_digest("lookup", row["tracking_digest"].strip().upper())
                    tracking_digest = self.report_digest("lookup", self.report_tracking_code(request_key_digest))
                    connection.execute(
                        "UPDATE reports SET tracking_digest=?,legacy_tracking_digest=?,idempotency_digest=?,request_digest=? WHERE id=?",
                        (tracking_digest, legacy_digest, request_key_digest, request_digest, row["id"]),
                    )
                else:
                    connection.execute(
                        "UPDATE reports SET request_digest=? WHERE id=?",
                        (request_digest, row["id"]),
                    )
        if legacy_tracking_column:
            connection.execute(
                "UPDATE events SET location=?,summary=? WHERE category='CITIZEN_REPORT'",
                (REPORT_REGION, REPORT_EVENT_SUMMARY),
            )
            connection.execute(
                "UPDATE evidence SET summary=? WHERE source_id='citysense-citizen-reports' AND substr(source_ref,1,7)='report:'",
                (REPORT_EVIDENCE_SUMMARY,),
            )
            connection.execute("UPDATE reports SET contact='' WHERE contact!=''")
            for audit in connection.execute(
                "SELECT id,details_json FROM audits WHERE action='CITIZEN_REPORT_SUBMITTED'"
            ).fetchall():
                details = decode(audit["details_json"], {})
                if isinstance(details, dict) and "tracking_code" in details:
                    details.pop("tracking_code", None)
                    connection.execute("UPDATE audits SET details_json=? WHERE id=?", (encode(details), audit["id"]))
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS reports_legacy_tracking ON reports(legacy_tracking_digest)")
        connection.execute("INSERT OR IGNORE INTO report_key_metadata(id,key_check) VALUES(1,?)", (key_check,))
        return migrated

    def _seed(self, connection: sqlite3.Connection) -> None:
        if connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]:
            return

        now = utc_now()
        sources = [
            ("open-meteo-air", "Open-Meteo 空气质量", "external", "FALLBACK", 1, None, "尚未同步，上游空气质量数据等待刷新"),
            ("open-meteo-weather", "Open-Meteo 天气", "external", "FALLBACK", 1, None, "尚未同步，上游天气数据等待刷新"),
            ("citysense-mock-resources", "公共资源模拟源", "mock", "ONLINE", 1, minutes_ago(2), "模拟资源占用率，仅用于课程演示"),
            ("citysense-mock-traffic", "交通模拟源", "mock", "ONLINE", 1, minutes_ago(1), COURSE_TRAFFIC_SOURCE_DETAIL),
            ("citysense-permit-fixture", "许可事件演示源", "fixture", "ONLINE", 1, minutes_ago(20), "静态样例，不代表真实市政记录"),
            ("citysense-citizen-reports", "市民报修记录", "citizen", "ONLINE", 0, now, "市民提交内容，未经现场核验"),
        ]
        connection.executemany(
            "INSERT INTO sources(id,name,kind,status,simulated,last_sync,detail) VALUES(?,?,?,?,?,?,?)",
            sources,
        )
        rules = [
            ("rule-aqi", "空气质量偏高", "european_aqi", ">", 100, "AQI", "HIGH", 1, "欧盟 AQI 高于 100 时创建环境事件"),
            ("rule-traffic", "交通拥堵", "congestion_index", ">", 75, "指数", "MEDIUM", 1, "拥堵指数高于 75 时创建交通事件"),
            ("rule-resource", "公共资源满载", "resource_occupancy", ">", 90, "%", "HIGH", 1, "资源占用率高于 90% 时创建资源事件"),
        ]
        connection.executemany(
            "INSERT INTO rules(id,name,metric,operator,threshold,unit,severity,enabled,description) VALUES(?,?,?,?,?,?,?,?,?)",
            rules,
        )

        samples = [
            ("obs-aqi-1", "open-meteo-air", "european_aqi", "AQI", 128, "AQI", "上海 · 徐汇区", minutes_ago(8), "DEMO", 1),
            ("obs-pm25-1", "open-meteo-air", "pm2_5", "PM2.5", 46.2, "µg/m³", "上海 · 徐汇区", minutes_ago(8), "DEMO", 1),
            ("obs-wind-1", "open-meteo-weather", "wind_speed_10m", "风速", 1.8, "m/s", "上海 · 徐汇区", minutes_ago(8), "DEMO", 1),
            ("obs-traffic-1", "citysense-mock-traffic", "congestion_index", "拥堵指数", 82, "指数", "上海 · 徐汇区 · 漕溪路", minutes_ago(1), "DEMO", 1),
            ("obs-resource-1", "citysense-mock-resources", "resource_occupancy", "资源占用率", 94, "%", "上海 · 徐汇区 · 漕河泾服务站", minutes_ago(2), "DEMO", 1),
            ("obs-temp-1", "open-meteo-weather", "temperature_2m", "气温", 21.4, "°C", "上海 · 徐汇区", minutes_ago(8), "DEMO", 1),
        ]
        connection.executemany(
            "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) VALUES(?,?,?,?,?,?,?,?,?,?)",
            samples,
        )
        events = [
            ("evt-aqi-2401", "徐汇区空气质量指数偏高", "ENVIRONMENT", "european_aqi", 128, "AQI", "HIGH", "PENDING_APPROVAL", "上海 · 徐汇区", "AQI 超过规则阈值。低风速可能影响污染物扩散，需运营人员核验证据后决定措施。", minutes_ago(12), now, "obs-aqi-1"),
            ("evt-traffic-2402", "漕溪路交通拥堵", "TRAFFIC", "congestion_index", 82, "指数", "MEDIUM", "OPEN", "上海 · 徐汇区 · 漕溪路", "模拟交通指数超过阈值，建议先核实相邻路段与事故信息。", minutes_ago(5), now, "obs-traffic-1"),
            ("evt-resource-2403", "漕河泾服务站资源接近满载", "RESOURCE", "resource_occupancy", 94, "%", "HIGH", "OPEN", "上海 · 徐汇区 · 漕河泾服务站", "模拟资源占用率达到 94%，需要确认容量和可替代服务点。", minutes_ago(3), now, "obs-resource-1"),
        ]
        connection.executemany(
            "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at,source_observation_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            events,
        )

        investigation_id = "inv-seed-aqi"
        connection.execute(
            "INSERT INTO investigations(id,event_id,status,attempts,started_at,completed_at,deadline) VALUES(?,?,?,?,?,?,?)",
            (investigation_id, "evt-aqi-2401", "COMPLETED", 1, minutes_ago(10), minutes_ago(9), minutes_ago(-1)),
        )
        evidence_rows = [
            ("evi-seed-aqi", investigation_id, "open-meteo-air", "obs-aqi-1", "徐汇区 AQI 为 128，超过 100 的演示规则阈值。", 0.92, minutes_ago(8), 1),
            ("evi-seed-wind", investigation_id, "open-meteo-weather", "obs-wind-1", "风速为 1.8 m/s；低风速是污染扩散较慢的一个候选解释，不能单独证明因果。", 0.69, minutes_ago(8), 1),
            ("evi-seed-permit", investigation_id, "citysense-permit-fixture", "permit-fixture-17", "静态演示许可样例没有道路坐标和事件发生时间，不能确认与本事件有关。", 0.0, minutes_ago(20), 1),
        ]
        connection.executemany(
            "INSERT INTO evidence(id,investigation_id,source_id,source_ref,summary,confidence,observed_at,simulated) VALUES(?,?,?,?,?,?,?,?)",
            evidence_rows,
        )
        connection.execute(
            "INSERT INTO plans(id,event_id,investigation_id,version,title,summary,risk_level,actions_json,evidence_ids_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "plan-seed-aqi-v1", "evt-aqi-2401", investigation_id, 1,
                "核验徐汇区空气质量并准备社区提醒",
                "先由运营人员核验 AQI 和观测时间。当前未接入可验证的施工记录；确认影响后才决定是否创建内部巡查工单或发布提醒。所有证据均为演示数据。",
                "MEDIUM",
                encode([
                    {"type": "CREATE_WORK_ORDER", "label": "创建内部巡查工单", "target": "徐汇区环境巡查组"},
                    {"type": "DRAFT_CITIZEN_NOTICE", "label": "生成待发布提醒", "target": "徐汇区居民"},
                ]),
                encode(["evi-seed-aqi", "evi-seed-wind", "evi-seed-permit"]),
                "PENDING_APPROVAL", minutes_ago(9),
            ),
        )
        connection.execute(
            "INSERT INTO audits(id,actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?,?)",
            ("audit-seed-1", "系统", "SEED_DEMO_DATA", "event", "evt-aqi-2401", encode({"note": "初始化的演示记录"}), now),
        )
