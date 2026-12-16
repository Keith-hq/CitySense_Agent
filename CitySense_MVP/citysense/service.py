from __future__ import annotations

import math
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .db import Database, decode, encode, utc_now
from .city_data import AIR_FIELDS, WEATHER_FIELDS, LOCATION, fetch_city_data, weather_description
from .llm import answer_city_question, ModelUnavailable


OBSERVATION_TTL = {
    "european_aqi": timedelta(hours=3),
    "pm2_5": timedelta(hours=3),
    "temperature_2m": timedelta(hours=6),
    "wind_speed_10m": timedelta(hours=6),
    "congestion_index": timedelta(minutes=30),
    "resource_occupancy": timedelta(minutes=60),
}


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class CitySenseService:
    def __init__(self, database: Database, live_fetcher: Callable[[], dict] = fetch_city_data):
        self.db = database
        self.live_fetcher = live_fetcher

    @staticmethod
    def _audit(conn: sqlite3.Connection, actor: str, action: str, entity_type: str, entity_id: str, details: dict) -> None:
        conn.execute(
            "INSERT INTO audits(id,actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (new_id("audit"), actor, action, entity_type, entity_id, encode(details), utc_now()),
        )

    @staticmethod
    def _event_title(metric: str, location: str) -> tuple[str, str]:
        titles = {
            "european_aqi": ("空气质量指标偏高", "ENVIRONMENT"),
            "congestion_index": ("交通拥堵指数偏高", "TRAFFIC"),
            "resource_occupancy": ("公共资源接近满载", "RESOURCE"),
        }
        title, category = titles.get(metric, ("城市运行指标异常", "OPERATIONS"))
        return f"{location} · {title}", category

    @staticmethod
    def _rule_for_metric(conn: sqlite3.Connection, metric: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM rules WHERE metric=? AND enabled=1", (metric,)).fetchone()

    @staticmethod
    def _location_parts(location: str) -> tuple[str, ...]:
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
        if row["quality"] in {"INVALID", "MISSING", "ERROR"} or row["source_status"] not in {"ONLINE", "FALLBACK"}:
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
        return {"id": event_id, "created": True, "duplicate": False}

    def bootstrap(self) -> dict:
        with self.db.reader() as conn:
            observations = conn.execute(
                "SELECT o.*, s.name AS source_name, s.status AS source_status "
                "FROM observations o JOIN sources s ON s.id=o.source_id "
                "WHERE o.rowid = (SELECT o2.rowid FROM observations o2 "
                "WHERE o2.metric=o.metric ORDER BY o2.observed_at DESC, o2.rowid DESC LIMIT 1) "
                "ORDER BY o.observed_at DESC"
            ).fetchall()
            sources = conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
            rules = conn.execute("SELECT * FROM rules ORDER BY severity DESC,name").fetchall()
            events = conn.execute("SELECT * FROM events ORDER BY CASE status WHEN 'PENDING_APPROVAL' THEN 0 WHEN 'OPEN' THEN 1 WHEN 'IN_PROGRESS' THEN 2 WHEN 'SIMULATED_COMPLETE' THEN 3 ELSE 4 END, detected_at DESC LIMIT 12").fetchall()
            counts = {row["status"]: row["count"] for row in conn.execute("SELECT status,COUNT(*) AS count FROM events GROUP BY status")}
            reports = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
            audits = conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0]
            forecast = self._latest_forecast(conn)
        return {
            "observations": [{**self._observation(as_dict(row)), 'current': self._observation_is_current(row) and row['source_status'] == 'ONLINE'} for row in observations],
            "forecast": forecast,
            "sources": [self._source(as_dict(row)) for row in sources],
            "rules": [self._rule(as_dict(row)) for row in rules],
            "events": [self._event(as_dict(row)) for row in events],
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

    def list_events(self, status: str | None = None) -> list[dict]:
        with self.db.reader() as conn:
            if status and status != "ALL":
                rows = conn.execute("SELECT * FROM events WHERE status=? ORDER BY detected_at DESC", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM events ORDER BY CASE status WHEN 'PENDING_APPROVAL' THEN 0 WHEN 'OPEN' THEN 1 WHEN 'IN_PROGRESS' THEN 2 WHEN 'SIMULATED_COMPLETE' THEN 3 ELSE 4 END, detected_at DESC").fetchall()
            return [self._event(as_dict(row)) for row in rows]

    def get_event(self, event_id: str) -> dict:
        with self.db.reader() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if event is None:
                raise ServiceError("找不到该事件。", 404)
            investigation = conn.execute("SELECT * FROM investigations WHERE event_id=? ORDER BY started_at DESC LIMIT 1", (event_id,)).fetchone()
            evidence = []
            if investigation:
                evidence = conn.execute(
                    "SELECT e.*,s.name AS source_name FROM evidence e JOIN sources s ON s.id=e.source_id WHERE investigation_id=? ORDER BY observed_at DESC",
                    (investigation["id"],),
                ).fetchall()
            plans = conn.execute("SELECT * FROM plans WHERE event_id=? ORDER BY version DESC", (event_id,)).fetchall()
            approvals = conn.execute(
                "SELECT a.*,p.title AS plan_title FROM approvals a JOIN plans p ON p.id=a.plan_id WHERE a.event_id=? ORDER BY a.decided_at DESC",
                (event_id,),
            ).fetchall()
            actions = conn.execute("SELECT * FROM actions WHERE event_id=? ORDER BY created_at DESC", (event_id,)).fetchall()
        result = self._event(as_dict(event))
        result["investigation"] = self._investigation(as_dict(investigation))
        result["evidence"] = [self._evidence(as_dict(item)) for item in evidence]
        result["plans"] = [self._plan(as_dict(item)) for item in plans]
        result["approvals"] = [self._approval(as_dict(item)) for item in approvals]
        result["actions"] = [self._action(as_dict(item)) for item in actions]
        return result

    def query_city(self, question: str) -> dict:
        text = (question or "").strip()
        if not text or len(text) > 200:
            raise ServiceError("请输入想查询的城市信息。")
        with self.db.reader() as conn:
            rows = conn.execute(
                "SELECT o.*, s.name AS source_name, s.status AS source_status FROM observations o "
                "JOIN sources s ON s.id=o.source_id WHERE o.rowid = "
                "(SELECT o2.rowid FROM observations o2 WHERE o2.metric=o.metric "
                "ORDER BY o2.observed_at DESC, o2.rowid DESC LIMIT 1) ORDER BY o.metric"
            ).fetchall()
            forecast = self._latest_forecast(conn)
        items = []
        for row in rows:
            item = self._observation(as_dict(row))
            item['current'] = self._observation_is_current(row) and row['source_status'] == 'ONLINE'
            items.append(item)
        try:
            answer = answer_city_question(text, items, forecast)
        except ModelUnavailable as exc:
            raise ServiceError(str(exc), 503) from None
        return {'answer': answer, 'items': items, 'forecast': forecast, 'mode': 'model', 'simulated': any(item['simulated'] for item in items)}

    @staticmethod
    def _latest_forecast(conn):
        row = conn.execute("SELECT f.*,s.status AS source_status FROM weather_forecasts f JOIN sources s ON s.id='open-meteo-weather' ORDER BY f.fetched_at DESC,f.rowid DESC LIMIT 1").fetchone()
        if not row:
            return None
        forecast = decode(row['data_json'], {})
        fetched = datetime.fromisoformat(row['fetched_at'])
        now = datetime.now(timezone.utc)
        forecast['hourly'] = [item for item in forecast.get('hourly', []) if item.get('valid_at') and datetime.fromisoformat(item['valid_at']).astimezone(timezone.utc) >= now - timedelta(hours=1)]
        today = (now + timedelta(hours=8)).date().isoformat()
        forecast['daily'] = [item for item in forecast.get('daily', []) if item.get('date', '') >= today]
        forecast.update({'fetched_at': row['fetched_at'], 'source_name': 'Open-Meteo 天气预报', 'location': LOCATION,
                         'current': row['source_status'] == 'ONLINE' and now - fetched <= timedelta(hours=3)})
        return forecast

    def submit_report(self, body: dict, actor: str) -> dict:
        issue_type = str(body.get("issue_type", "")).strip()
        description = str(body.get("description", "")).strip()
        location = str(body.get("location", "")).strip()
        contact = str(body.get("contact", "")).strip()
        key = str(body.get("idempotency_key", "")).strip()
        if body.get("confirmed") is not True:
            raise ServiceError("请先确认提交报修。")
        if issue_type not in {"道路设施", "环境卫生", "公共资源", "照明设施", "其他"}:
            raise ServiceError("请选择有效的问题类型。")
        if len(description) < 5 or len(description) > 1000:
            raise ServiceError("问题描述请填写 5 至 1000 个字符。")
        if not location or len(location) > 160:
            raise ServiceError("请填写问题地点（最多 160 个字符）。")
        if not key or len(key) > 128:
            raise ServiceError("提交编号缺失，请刷新页面后重试。")
        if len(contact) > 80:
            raise ServiceError("联系电话最多填写 80 个字符。")
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT * FROM reports WHERE idempotency_key=?", (key,)).fetchone()
            if existing:
                return self._report(as_dict(existing))
            report_id = new_id("report")
            event_id = new_id("evt")
            tracking = f"CS-{datetime.now().strftime('%y%m%d')}-{secrets.token_hex(12).upper()}"
            now = utc_now()
            title = f"市民报修 · {issue_type}"
            summary = f"{location}：{description}"
            conn.execute(
                "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, title, "CITIZEN_REPORT", "citizen_report", 0, "件", "MEDIUM", "OPEN", location, summary, now, now),
            )
            conn.execute(
                "INSERT INTO reports(id,event_id,tracking_code,issue_type,description,location,contact,status,idempotency_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (report_id, event_id, tracking, issue_type, description, location, contact, "RECEIVED", key, now),
            )
            self._audit(conn, actor, "CITIZEN_REPORT_SUBMITTED", "report", report_id, {"tracking_code": tracking, "event_id": event_id, "issue_type": issue_type})
            row = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
            return self._report(as_dict(row))

    def get_report(self, tracking_code: str) -> dict:
        with self.db.reader() as conn:
            row = conn.execute(
                "SELECT r.tracking_code,r.issue_type,r.location,r.created_at,e.status AS event_status "
                "FROM reports r JOIN events e ON e.id=r.event_id WHERE r.tracking_code=?",
                (tracking_code.strip().upper(),),
            ).fetchone()
            if row is None:
                raise ServiceError("没有找到该跟踪编号。", 404)
            status = {
                "PENDING_APPROVAL": "UNDER_REVIEW",
                "IN_PROGRESS": "IN_PROGRESS",
                "SIMULATED_COMPLETE": "IN_PROGRESS",
                "RESOLVED": "RESOLVED",
                "CANCELLED": "CANCELLED",
            }.get(row["event_status"], "RECEIVED")
            return {
                "tracking_code": row["tracking_code"],
                "issue_type": row["issue_type"],
                "location": row["location"],
                "status": status,
                "created_at": row["created_at"],
            }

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
        label, unit, source_id, location = specs[metric]
        observation_id = new_id("obs")
        now = utc_now()
        with self.db.transaction() as conn:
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

    def refresh_data(self, actor: str) -> dict:
        try:
            payload = self.live_fetcher()
        except Exception:
            payload = {'live': False}
        air_live = bool(payload.get('air_live', payload.get('live')))
        weather_live = bool(payload.get('weather_live', payload.get('live')))
        live = air_live or weather_live
        detail = '空气和天气数据已更新' if air_live and weather_live else '部分数据源不可用，保留上次数据' if live else '数据源不可用，保留上次数据'
        now = utc_now()
        specs = {
            'european_aqi': ('欧洲 AQI', 'AQI'), 'pm2_5': ('PM2.5', 'µg/m³'), 'pm10': ('PM10', 'µg/m³'),
            'nitrogen_dioxide': ('二氧化氮', 'µg/m³'), 'ozone': ('臭氧', 'µg/m³'), 'sulphur_dioxide': ('二氧化硫', 'µg/m³'), 'carbon_monoxide': ('一氧化碳', 'µg/m³'),
            'temperature_2m': ('气温', '°C'), 'relative_humidity_2m': ('相对湿度', '%'), 'apparent_temperature': ('体感温度', '°C'),
            'precipitation': ('降水量', 'mm'), 'rain': ('降雨量', 'mm'), 'showers': ('阵雨量', 'mm'), 'snowfall': ('降雪量', 'cm'),
            'weather_code': ('天气状况', 'WMO代码'), 'cloud_cover': ('云量', '%'), 'surface_pressure': ('地面气压', 'hPa'),
            'wind_speed_10m': ('风速', 'm/s'), 'wind_direction_10m': ('风向', '°'), 'wind_gusts_10m': ('阵风', 'm/s'),
        }
        ids = []
        with self.db.transaction() as conn:
            for metric in AIR_FIELDS + WEATHER_FIELDS:
                source_live = air_live if metric in AIR_FIELDS else weather_live
                value = payload.get(metric)
                if value is None or not source_live:
                    continue
                label, unit = specs[metric]
                observation_id = new_id("obs")
                source_id = "open-meteo-air" if metric in AIR_FIELDS else "open-meteo-weather"
                observed_at = payload.get('air_observed_at' if metric in AIR_FIELDS else 'weather_observed_at') or payload.get('observed_at') or now
                conn.execute(
                    "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated,interval_seconds) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (observation_id, source_id, metric, label, float(value), unit, LOCATION, observed_at, 'GOOD', 0, payload.get('air_interval_seconds' if metric in AIR_FIELDS else 'weather_interval_seconds')),
                )
                ids.append(observation_id)
                self._detect_event(conn, observation_id, actor)
            if weather_live and payload.get('forecast'):
                conn.execute('INSERT INTO weather_forecasts(id,fetched_at,data_json) VALUES(?,?,?)', (new_id('forecast'), now, encode(payload['forecast'])))
            for source_id, ok in (("open-meteo-air", air_live), ("open-meteo-weather", weather_live)):
                conn.execute("UPDATE sources SET status=?,simulated=?,last_sync=CASE WHEN ? THEN ? ELSE last_sync END,detail=? WHERE id=?", ('ONLINE' if ok else 'FALLBACK', 0 if ok else 1, ok, now, '外部数据已更新' if ok else '刷新失败，保留先前数据') + (source_id,))
            self._audit(conn, actor, "DATA_REFRESHED", "source", "open-meteo-air", {"live": live, "observations": len(ids), "detail": detail})
        return {"live": live, "detail": detail, "observations": [self.get_observation(item) for item in ids]}

    def investigate(self, event_id: str, actor: str) -> dict:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.db.transaction() as conn:
            event = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if event is None:
                raise ServiceError("找不到该事件。", 404)
            if event["status"] in {"RESOLVED", "SIMULATED_COMPLETE"}:
                raise ServiceError("已关闭事件不能重新调查。", 409)
            investigation_id = new_id("inv")
            conn.execute(
                "INSERT INTO investigations(id,event_id,status,attempts,started_at,deadline) VALUES(?,?,?,?,?,?)",
                (investigation_id, event_id, "RUNNING", 1, now.isoformat(), (now + timedelta(seconds=30)).isoformat()),
            )
            self._audit(conn, actor, "INVESTIGATION_STARTED", "investigation", investigation_id, {"event_id": event_id})

            obs_rows = conn.execute(
                "SELECT o.*,s.name AS source_name,s.status AS source_status FROM observations o "
                "JOIN sources s ON s.id=o.source_id "
                "WHERE o.metric IN ('european_aqi','pm2_5','wind_speed_10m','temperature_2m','congestion_index','resource_occupancy') "
                "ORDER BY observed_at DESC"
            ).fetchall()
            latest = {}
            for row in obs_rows:
                if self._same_area(event["location"], row["location"]) and self._observation_is_current(row, now):
                    latest.setdefault(row["metric"], row)
            evidence_specs = []
            source_metric = conn.execute(
                "SELECT o.*,s.name AS source_name,s.status AS source_status FROM observations o "
                "JOIN sources s ON s.id=o.source_id WHERE o.id=?",
                (event["source_observation_id"],),
            ).fetchone() if event["source_observation_id"] else None
            if source_metric:
                if self._same_area(event["location"], source_metric["location"]):
                    freshness = "当前观测" if self._observation_is_current(source_metric, now) else "历史触发观测，已超出当前有效期"
                    evidence_specs.append((source_metric, f"{source_metric['label']}为 {source_metric['value']:g}{source_metric['unit']}；{freshness}，需运营人员复核。", 0.0))
            report = None
            if event["category"] == "CITIZEN_REPORT":
                report = conn.execute("SELECT * FROM reports WHERE event_id=?", (event_id,)).fetchone()
                if report:
                    source = conn.execute("SELECT * FROM sources WHERE id='citysense-citizen-reports'").fetchone()
                    summary = f"市民提交了“{report['issue_type']}”报修：{report['description']}。报修信息尚未现场核验。"
                    evidence_specs.append((None, summary, 0.0, source, f"report:{report['id']}", report["created_at"], 0))
            elif event["category"] == "ENVIRONMENT":
                wind = latest.get("wind_speed_10m")
                if wind:
                    evidence_specs.append((wind, f"同一试点区域风速为 {wind['value']:g}m/s；仅作环境背景，不能证明 AQI 原因。", 0.0))
            elif event["category"] == "TRAFFIC":
                aqi = latest.get("european_aqi")
                if aqi:
                    evidence_specs.append((aqi, f"徐汇区 AQI 为 {aqi['value']:g}；仅为区域背景，不能判断拥堵原因。", 0.0))
            elif event["category"] == "RESOURCE":
                traffic = latest.get("congestion_index")
                if traffic:
                    evidence_specs.append((traffic, f"同一试点区域交通指数为 {traffic['value']:g}；仅作区域背景，不能证明服务点容量。", 0.0))

            evidence_ids = []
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
                conn.execute(
                    "INSERT INTO evidence(id,investigation_id,source_id,source_ref,summary,confidence,observed_at,simulated) VALUES(?,?,?,?,?,?,?,?)",
                    (evidence_id, investigation_id, source_id, source_ref, summary, confidence, observed_at, simulated),
                )

            prior_version = conn.execute("SELECT COALESCE(MAX(version),0) FROM plans WHERE event_id=?", (event_id,)).fetchone()[0]
            version = prior_version + 1
            plan_id = new_id("plan")
            title, action_list = self._plan_for_event(event, evidence_ids, report["issue_type"] if report else None)
            summary = self._plan_summary(event, evidence_specs, report["issue_type"] if report else None)
            risk = "HIGH" if event["severity"] == "HIGH" else "MEDIUM"
            conn.execute(
                "INSERT INTO plans(id,event_id,investigation_id,version,title,summary,risk_level,actions_json,evidence_ids_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (plan_id, event_id, investigation_id, version, title, summary, risk, encode(action_list), encode(evidence_ids), "PENDING_APPROVAL", now.isoformat()),
            )
            conn.execute("UPDATE investigations SET status='COMPLETED',completed_at=? WHERE id=?", (utc_now(), investigation_id))
            conn.execute("UPDATE events SET status='PENDING_APPROVAL',updated_at=? WHERE id=?", (utc_now(), event_id))
            self._audit(conn, actor, "PLAN_DRAFTED", "plan", plan_id, {"event_id": event_id, "version": version, "evidence_count": len(evidence_ids), "engine": "deterministic-demo"})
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
            return "核验拥堵原因并协调交通巡查", [
                {"type": "CREATE_WORK_ORDER", "label": "创建交通巡查工单", "target": "徐汇区交通协调组"},
                {"type": "RUN_SIGNAL_SIM", "label": "运行信号配时模拟", "target": "演示仿真环境"},
            ]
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
                conn.execute("UPDATE plans SET status='APPROVED' WHERE id=?", (plan_id,))
                conn.execute("UPDATE events SET status='IN_PROGRESS',updated_at=? WHERE id=?", (now, event_id))
            elif decision == "REJECT":
                conn.execute("UPDATE plans SET status='REJECTED' WHERE id=?", (plan_id,))
                conn.execute("UPDATE events SET status='OPEN',updated_at=? WHERE id=?", (now, event_id))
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
                    clean_actions.append({"type": action["type"], "label": str(action.get("label", "受控动作"))[:100], "target": str(action.get("target", "运营组"))[:100]})
                if not clean_actions:
                    raise ServiceError("至少保留一项受控动作。")
                conn.execute(
                    "INSERT INTO plans(id,event_id,investigation_id,version,title,summary,risk_level,actions_json,evidence_ids_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (new_plan_id, event_id, plan["investigation_id"], version, title[:120], summary[:1000], plan["risk_level"], encode(clean_actions), plan["evidence_ids_json"], "PENDING_APPROVAL", now),
                )
                conn.execute("UPDATE events SET status='PENDING_APPROVAL',updated_at=? WHERE id=?", (now, event_id))
            conn.execute(
                "INSERT INTO approvals(id,event_id,plan_id,plan_version,decision,approver,note,decided_at) VALUES(?,?,?,?,?,?,?,?)",
                (approval_id, event_id, plan_id, plan["version"], decision, actor, note, now),
            )
            self._audit(conn, actor, f"PLAN_{decision}", "plan", plan_id, {"event_id": event_id, "version": plan["version"], "note": note})
        return self.get_event(event_id)

    def execute_approved_plan(self, event_id: str, body: dict, actor: str) -> dict:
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
            existing = conn.execute("SELECT * FROM actions WHERE plan_id=? ORDER BY created_at", (plan_id,)).fetchall()
            if existing:
                return {"actions": [self._action(as_dict(item)) for item in existing], "event": self.get_event(event_id), "idempotent_replay": True}
            if plan["version"] != expected_version or plan["status"] != "APPROVED":
                raise ServiceError("只有当前版本已批准的方案才能执行。", 409)
            latest = conn.execute("SELECT id FROM plans WHERE event_id=? ORDER BY version DESC LIMIT 1", (event_id,)).fetchone()
            if latest["id"] != plan_id:
                raise ServiceError("旧方案版本不能执行。", 409)
            actions = decode(plan["actions_json"], [])
            now = utc_now()
            created = []
            for index, item in enumerate(actions):
                key = f"{event_id}:{plan_id}:v{expected_version}:{index}:{item['type']}"
                action_id = new_id("action")
                receipt = {
                    "mode": "SIMULATED",
                    "message": "演示动作已记录；未向真实市政系统发送请求。",
                    "target": item["target"],
                    "reference": f"SIM-{secrets.token_hex(3).upper()}",
                }
                conn.execute(
                    "INSERT INTO actions(id,event_id,plan_id,plan_version,action_type,idempotency_key,status,receipt_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (action_id, event_id, plan_id, expected_version, item["type"], key, "SIMULATED_SUCCESS", encode(receipt), now),
                )
                created.append(action_id)
            conn.execute("UPDATE events SET status='SIMULATED_COMPLETE',updated_at=? WHERE id=?", (now, event_id))
            self._audit(conn, actor, "APPROVED_ACTIONS_EXECUTED", "plan", plan_id, {"event_id": event_id, "version": expected_version, "actions": len(created)})
            rows = conn.execute("SELECT * FROM actions WHERE plan_id=? ORDER BY created_at", (plan_id,)).fetchall()
            result_actions = [self._action(as_dict(item)) for item in rows]
        return {"actions": result_actions, "event": self.get_event(event_id), "idempotent_replay": False}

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
            self._audit(conn, actor, "EVENT_CLOSED_AFTER_FIELD_VERIFICATION", "event", event_id, {"note": note})
        return self.get_event(event_id)

    def update_rule(self, rule_id: str, body: dict, actor: str) -> dict:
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
            enabled = bool(body.get("enabled", row["enabled"]))
            conn.execute("UPDATE rules SET threshold=?,enabled=? WHERE id=?", (threshold, 1 if enabled else 0, rule_id))
            self._audit(conn, actor, "RULE_UPDATED", "rule", rule_id, {"threshold": threshold, "enabled": enabled})
            return self._rule(as_dict(conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()))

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
            rows = conn.execute("SELECT * FROM reports ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 100)),)).fetchall()
        return [self._report(as_dict(row)) for row in rows]

    @staticmethod
    def _source(row: dict | None) -> dict | None:
        if row is None:
            return None
        row["simulated"] = bool(row["simulated"])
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
        return row

    @staticmethod
    def _event(row: dict | None) -> dict | None:
        return row

    @staticmethod
    def _investigation(row: dict | None) -> dict | None:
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

    @staticmethod
    def _report(row: dict | None) -> dict | None:
        return row
