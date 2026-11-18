import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from citysense.db import Database
from citysense.service import CitySenseService, ServiceError


class CitySenseServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "test.sqlite3")
        self.service = CitySenseService(self.db, live_fetcher=lambda: {"live": False})

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_investigation_requires_approval_before_simulated_execution(self):
        event = self.service.investigate("evt-traffic-2402", "运营演示用户")
        self.assertEqual(event["status"], "PENDING_APPROVAL")
        self.assertGreaterEqual(len(event["evidence"]), 2)
        plan = event["plans"][0]
        self.assertEqual(plan["status"], "PENDING_APPROVAL")

        with self.assertRaises(ServiceError) as error:
            self.service.execute_approved_plan(event["id"], {"plan_id": plan["id"], "expected_version": plan["version"]}, "运营演示用户")
        self.assertEqual(error.exception.status, 409)

        approved = self.service.decide_plan(event["id"], plan["id"], {"decision": "APPROVE", "expected_version": plan["version"]}, "运营演示用户")
        self.assertEqual(approved["plans"][0]["status"], "APPROVED")
        result = self.service.execute_approved_plan(event["id"], {"plan_id": plan["id"], "expected_version": plan["version"]}, "运营演示用户")
        self.assertEqual(result["event"]["status"], "SIMULATED_COMPLETE")
        self.assertEqual(len(result["actions"]), 2)
        self.assertTrue(all(action["status"] == "SIMULATED_SUCCESS" for action in result["actions"]))

        with self.assertRaises(ServiceError):
            self.service.close_event(event["id"], {"note": ""}, "运营演示用户")
        closed = self.service.close_event(event["id"], {"note": "值班人员已核实现场恢复正常。"}, "运营演示用户")
        self.assertEqual(closed["status"], "RESOLVED")

        replay = self.service.execute_approved_plan(event["id"], {"plan_id": plan["id"], "expected_version": plan["version"]}, "运营演示用户")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(len(replay["actions"]), 2)
        self.assertEqual(replay["event"]["status"], "RESOLVED")

    def test_modification_creates_new_version_and_invalidates_old_plan(self):
        event = self.service.get_event("evt-aqi-2401")
        old_plan = event["plans"][0]
        updated = self.service.decide_plan(
            event["id"], old_plan["id"],
            {
                "decision": "MODIFY",
                "expected_version": old_plan["version"],
                "note": "先补充数据时效说明",
                "modification": {"title": "先核验最新观测数据", "summary": "复核观测时间和周边施工数据后再决定是否提醒。"},
            },
            "运营演示用户",
        )
        latest = updated["plans"][0]
        self.assertEqual(latest["version"], old_plan["version"] + 1)
        self.assertEqual(latest["status"], "PENDING_APPROVAL")
        self.assertEqual(updated["plans"][1]["status"], "SUPERSEDED")
        with self.assertRaises(ServiceError):
            self.service.decide_plan(event["id"], old_plan["id"], {"decision": "APPROVE", "expected_version": old_plan["version"]}, "运营演示用户")

    def test_citizen_report_requires_confirmation_and_deduplicates(self):
        payload = {
            "issue_type": "道路设施",
            "description": "路口行人信号灯不亮，请安排检查。",
            "location": "漕溪路与田林路路口",
            "confirmed": True,
            "idempotency_key": "report-test-1",
        }
        with self.assertRaises(ServiceError):
            self.service.submit_report({**payload, "confirmed": False}, "市民演示用户")
        first = self.service.submit_report(payload, "市民演示用户")
        second = self.service.submit_report(payload, "市民演示用户")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.service.get_report(first["tracking_code"])["status"], "RECEIVED")

    def test_simulation_applies_rule_and_prevents_duplicate_active_events(self):
        with self.db.transaction() as conn:
            conn.execute("UPDATE events SET status='RESOLVED' WHERE metric='resource_occupancy'")
        first = self.service.simulate_observation({"metric": "resource_occupancy", "value": 96}, "运营演示用户")
        self.assertTrue(first["event"]["created"])
        self.assertTrue(first["observation"]["simulated"])
        second = self.service.simulate_observation({"metric": "resource_occupancy", "value": 97}, "运营演示用户")
        self.assertTrue(second["event"]["duplicate"])

    def test_duplicate_detection_is_scoped_to_location_and_refreshes_event_value(self):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with self.db.transaction() as conn:
            for observation_id, value in (("obs-jingan-resource-1", 96), ("obs-jingan-resource-2", 98)):
                conn.execute(
                    "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) VALUES(?,?,?,?,?,?,?,?,?,1)",
                    (observation_id, "citysense-mock-resources", "resource_occupancy", "资源占用率", value, "%", "上海 · 静安区 · 静安寺服务点", now, "DEMO"),
                )
                outcome = self.service._detect_event(conn, observation_id, "运营演示用户")
                if observation_id.endswith("1"):
                    self.assertTrue(outcome["created"])
                    jingan_event_id = outcome["id"]
                else:
                    self.assertTrue(outcome["duplicate"])

        event = self.service.get_event(jingan_event_id)
        self.assertEqual(event["value"], 98)
        self.assertEqual(event["source_observation_id"], "obs-jingan-resource-2")
        self.assertNotEqual(jingan_event_id, "evt-resource-2403")

    def test_new_observation_does_not_mutate_a_plan_waiting_for_approval(self):
        observed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) VALUES(?,?,?,?,?,?,?,?,?,1)",
                ("obs-aqi-pending-review", "open-meteo-air", "european_aqi", "AQI", 140, "AQI", "上海 · 徐汇区", observed_at, "DEMO"),
            )
            outcome = self.service._detect_event(conn, "obs-aqi-pending-review", "定时数据监测")

        self.assertTrue(outcome["duplicate"])
        event = self.service.get_event("evt-aqi-2401")
        self.assertEqual(event["value"], 128)
        self.assertEqual(event["source_observation_id"], "obs-aqi-1")
        self.assertEqual(event["plans"][0]["status"], "PENDING_APPROVAL")

    def test_investigation_excludes_stale_and_other_district_observations(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.db.transaction() as conn:
            for observation_id, metric, label, value, location, observed_at in (
                ("obs-jingan-traffic", "congestion_index", "拥堵指数", 88, "上海 · 静安区 · 南京西路", now.isoformat()),
                ("obs-jingan-aqi-fresh", "european_aqi", "AQI", 80, "上海 · 静安区", (now - timedelta(minutes=5)).isoformat()),
                ("obs-jingan-wind-old", "wind_speed_10m", "风速", 1.0, "上海 · 静安区", (now - timedelta(hours=8)).isoformat()),
            ):
                source_id = "citysense-mock-traffic" if metric == "congestion_index" else "open-meteo-air" if metric == "european_aqi" else "open-meteo-weather"
                unit = "指数" if metric == "congestion_index" else "AQI" if metric == "european_aqi" else "m/s"
                conn.execute(
                    "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) VALUES(?,?,?,?,?,?,?,?,?,1)",
                    (observation_id, source_id, metric, label, value, unit, location, observed_at, "DEMO"),
                )
            outcome = self.service._detect_event(conn, "obs-jingan-traffic", "运营演示用户")
            event_id = outcome["id"]

        event = self.service.investigate(event_id, "运营演示用户")
        evidence_refs = {item["source_ref"] for item in event["evidence"]}
        self.assertIn("obs-jingan-traffic", evidence_refs)
        self.assertIn("obs-jingan-aqi-fresh", evidence_refs)
        self.assertNotIn("obs-aqi-1", evidence_refs)
        self.assertNotIn("obs-jingan-wind-old", evidence_refs)

    def test_rule_update_is_bounded(self):
        updated = self.service.update_rule("rule-aqi", {"threshold": 115, "enabled": False}, "管理员演示用户")
        self.assertEqual(updated["threshold"], 115)
        self.assertFalse(updated["enabled"])
        with self.assertRaises(ServiceError):
            self.service.update_rule("rule-aqi", {"threshold": 999}, "管理员演示用户")
        with self.assertRaises(ServiceError):
            self.service.update_rule("rule-aqi", {"threshold": float("nan")}, "管理员演示用户")
        with self.assertRaises(ServiceError):
            self.service.simulate_observation({"metric": "european_aqi", "value": float("nan")}, "运营演示用户")


if __name__ == "__main__":
    unittest.main()
