from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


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
    simulated INTEGER NOT NULL DEFAULT 0,
    last_sync TEXT,
    detail TEXT NOT NULL DEFAULT ''
);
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
    tracking_code TEXT NOT NULL UNIQUE,
    issue_type TEXT NOT NULL,
    description TEXT NOT NULL,
    location TEXT NOT NULL,
    contact TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id)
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
            connection.executescript(SCHEMA)
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(observations)')}
            if 'interval_seconds' not in columns:
                connection.execute('ALTER TABLE observations ADD COLUMN interval_seconds INTEGER')
            self._seed(connection)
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

    def _seed(self, connection: sqlite3.Connection) -> None:
        if connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]:
            return

        now = utc_now()
        sources = [
            ("open-meteo-air", "Open-Meteo 空气质量", "external", "FALLBACK", 1, minutes_ago(8), "上次刷新未配置外网；当前使用演示数据"),
            ("open-meteo-weather", "Open-Meteo 天气", "external", "FALLBACK", 1, minutes_ago(8), "天气观测以演示数据展示"),
            ("citysense-mock-resources", "公共资源模拟源", "mock", "ONLINE", 1, minutes_ago(2), "模拟资源占用率，仅用于课程演示"),
            ("citysense-mock-traffic", "交通模拟源", "mock", "ONLINE", 1, minutes_ago(1), "模拟交通指数，仅用于课程演示"),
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
