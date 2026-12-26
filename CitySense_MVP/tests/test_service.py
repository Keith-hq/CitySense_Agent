import os
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from citysense.db import Database
from citysense.service import CitySenseService, ServiceError


class CitySenseServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp_dir.name) / "test.sqlite3")
        self.service = CitySenseService(self.db, live_fetcher=lambda: {"live": False})

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_course_approval_window_allows_a_class_pause_but_blocks_expired_approval(self):
        for delay, allowed in ((timedelta(minutes=12), True), (timedelta(hours=25), False)):
            with self.subTest(delay=delay):
                report = self.service.submit_report({
                    "issue_type": "照明设施", "location": "榆湾路口", "description": "这里的路灯一直不亮。",
                    "confirmed": True, "idempotency_key": str(uuid.uuid4()),
                }, "citizen")
                event_id = report["event_id"]
                plan = self.service.investigate(event_id, "operator")["plans"][0]
                self.service.decide_plan(event_id, plan["id"], {
                    "decision": "APPROVE", "expected_version": plan["version"],
                }, "reviewer:test")
                approved_at = datetime.now(timezone.utc) - delay
                with self.db.transaction() as conn:
                    conn.execute("UPDATE approvals SET decided_at=? WHERE plan_id=?", (approved_at.isoformat(), plan["id"]))
                details = self.service.get_event(event_id)["plans"][0]
                self.assertEqual(datetime.fromisoformat(details["approval_valid_until"]), approved_at + timedelta(days=1))
                action = {"plan_id": plan["id"], "expected_version": plan["version"]}
                if allowed:
                    executed = self.service.execute_approved_plan(event_id, action, "operator", staff_approved=True)
                    self.assertEqual(len(executed["event"]["work_orders"]), 1)
                else:
                    with self.assertRaisesRegex(ServiceError, "方案批准已失效"):
                        self.service.execute_approved_plan(event_id, action, "operator", staff_approved=True)
                    self.assertEqual(self.service.get_event(event_id)["work_orders"], [])

    def test_report_exceptions_keep_the_original_tracking_code_and_work_order(self):
        self.service = CitySenseService(self.db, service_stub=True)
        report = self.service.submit_report({
            "issue_type": "照明设施", "location": "社区路口", "description": "路口路灯无法正常照明。",
            "confirmed": True, "idempotency_key": str(uuid.uuid4()),
        }, "citizen")
        token = report["tracking_code"]
        event_id = report["event_id"]
        self.service.investigate(event_id, "worker", queued=True)
        automated = self.service.get_event(event_id)
        manual = self.service.investigate(event_id, "operator", expected_plan_version=0)
        self.assertEqual(manual["plans"], automated["plans"])
        self.assertEqual(manual["investigation"]["id"], automated["investigation"]["id"])
        first, = manual["plans"]
        self.service.decide_plan(event_id, first["id"], {
            "decision": "REJECT", "note": "需确认具体路灯位置", "expected_version": first["version"],
        }, "reviewer:test")
        returned = self.service.lookup_report(token)
        self.assertEqual(returned["status"], "RETURNED")
        self.assertNotIn("具体路灯位置", str(returned))
        requested = self.service.request_report_details(event_id, {"kind": "LOCATION"}, "operator")
        self.assertEqual(requested["status"], "WAITING_FOR_DETAILS")
        request = self.service.lookup_report(token)["information_request"]
        with self.assertRaisesRegex(ServiceError, "仍待补充"):
            self.service.investigate(event_id, "operator")
        with self.assertRaisesRegex(ServiceError, "请求已改变"):
            self.service.supplement_report({
                "tracking_code": token, "request_id": request["id"] + 1, "details": "榆湾路口东侧人行道",
            }, "citizen")
        payload = {"tracking_code": token, "request_id": request["id"], "details": "榆湾路口东侧人行道"}
        received = self.service.supplement_report(payload, "citizen")
        self.assertEqual(received["status"], "INFO_RECEIVED")
        self.assertNotIn(payload["details"], str(received))
        with self.assertRaisesRegex(ServiceError, "请求已改变"):
            self.service.supplement_report(payload, "citizen")
        self.db.initialize()
        self.assertEqual(self.service.lookup_report(token)["status"], "INFO_RECEIVED")
        investigated = self.service.investigate(event_id, "operator")
        self.assertTrue(any("新增市民补充说明" in row["summary"] for row in investigated["evidence"]))
        self.assertTrue(any("XH-LT-014" in row["summary"] for row in investigated["evidence"]))
        second = investigated["plans"][0]
        self.assertEqual(second["version"], first["version"] + 1)
        self.service.decide_plan(event_id, second["id"], {
            "decision": "APPROVE", "expected_version": second["version"],
        }, "reviewer:test")
        action = {"plan_id": second["id"], "expected_version": second["version"]}
        dispatched = self.service.execute_approved_plan(event_id, action, "operator")["event"]
        order_id = self.service.lookup_report(token)["work_order_id"]
        failed_request = {"outcome": "FAILED", "note": "夜间复查发现路灯仍未恢复。",
                          "expected_update_id": dispatched["report"]["latest_update_id"]}
        failed = self.service.record_repair_result(event_id, failed_request, "operator")
        self.assertEqual(self.service.lookup_report(token)["status"], "NEEDS_REPAIR")
        with self.assertRaisesRegex(ServiceError, "等待现场核验"):
            self.service.close_event(event_id, {"note": "现场已复核所有设施状态。"}, "operator")
        self.assertTrue(self.service.execute_approved_plan(event_id, action, "operator")["idempotent_replay"])
        with self.assertRaisesRegex(ServiceError, "处理记录已更新"):
            self.service.record_repair_result(event_id, failed_request, "operator")
        repaired = self.service.record_repair_result(event_id, {
            "outcome": "READY", "note": "维修组已更换灯具和接线端子。",
            "expected_update_id": failed["report"]["latest_update_id"],
        }, "operator")
        self.assertEqual(repaired["status"], "SIMULATED_COMPLETE")
        self.assertEqual(self.service.lookup_report(token)["status"], "AWAITING_RECHECK")
        self.service.close_event(event_id, {"note": "现场复验已恢复正常照明。"}, "operator")
        final = self.service.lookup_report(token)
        self.assertEqual(final["status"], "RESOLVED")
        self.assertEqual(final["work_order_id"], order_id)
        self.assertEqual([row["stage"] for row in reversed(final["history"])], [
            "RECEIVED", "UNDER_REVIEW", "RETURNED", "NEEDS_INFO", "INFO_RECEIVED", "UNDER_REVIEW",
            "IN_PROGRESS", "AWAITING_VERIFICATION", "NEEDS_REPAIR", "AWAITING_RECHECK", "RESOLVED",
        ])

    def test_approved_course_notice_is_visible_until_closed_and_stays_out_of_staff_mode(self):
        self.service = CitySenseService(self.db, service_stub=True)
        with self.assertRaisesRegex(ServiceError, "0% 至 100%"):
            self.service.simulate_observation({"metric": "resource_occupancy", "value": 150}, "operator")
        event_id = self.service.simulate_observation(
            {"metric": "resource_occupancy", "value": 96}, "operator",
        )["event"]["id"]
        plan = self.service.investigate(event_id, "operator")["plans"][0]
        self.assertEqual(self.service.public_alerts(citizen=True, course_mode=True), [])
        self.service.decide_plan(event_id, plan["id"], {
            "decision": "APPROVE", "expected_version": plan["version"],
        }, "reviewer:test")
        self.assertEqual(self.service.public_alerts(citizen=True, course_mode=True), [])
        result = self.service.execute_approved_plan(event_id, {
            "plan_id": plan["id"], "expected_version": plan["version"],
        }, "operator", course_mode=True)
        notice = next(action for action in result["actions"] if action["action_type"] == "DRAFT_CITIZEN_NOTICE")
        self.assertEqual(notice["receipt"]["mode"], "IN_APP")
        alerts = self.service.public_alerts(citizen=True, course_mode=True)
        self.assertEqual([(alert["id"], alert["reference"]) for alert in alerts],
                         [(event_id, notice["receipt"]["reference"])])
        self.assertEqual(self.service.public_alerts(citizen=True), [])
        self.service.update_source("citysense-mock-resources", {"enabled": False, "reason": "测试提醒发布后停用来源"}, "admin")
        self.assertEqual(self.service.public_alerts(citizen=True, course_mode=True), [])
        self.service.update_source("citysense-mock-resources", {"enabled": True, "reason": "测试恢复提醒来源"}, "admin")
        self.assertEqual(self.service.public_alerts(citizen=True, course_mode=True)[0]["id"], event_id)
        self.service.close_event(event_id, {"note": "现场复验确认资源占用已恢复。"}, "operator")
        self.assertEqual(self.service.public_alerts(citizen=True, course_mode=True), [])

    def test_urgent_report_is_escalated_before_investigation_and_keeps_its_priority_on_replay(self):
        common = {"issue_type": "道路设施", "location": "测试路口", "confirmed": True}
        routine = self.service.submit_report({
            **common, "description": "护栏损坏，没有人员受伤。", "idempotency_key": str(uuid.uuid4()),
        }, "市民")
        payload = {**common, "description": "道路突然坍塌，有人员受伤，需要紧急救援。",
                   "idempotency_key": str(uuid.uuid4())}
        urgent = self.service.submit_report(payload, "市民")
        detail = self.service.get_event(urgent["event_id"])
        self.assertFalse(routine["urgent"])
        self.assertTrue(urgent["urgent"])
        self.assertEqual(detail["severity"], "HIGH")
        self.assertIn("优先接管", detail["escalation"]["reason"])
        self.assertEqual(self.service.list_events()[0]["id"], urgent["event_id"])
        replay = self.service.submit_report(payload, "市民")
        self.assertEqual(replay["event_id"], urgent["event_id"])
        self.assertTrue(replay["urgent"])
        self.assertTrue(self.service.lookup_report(urgent["tracking_code"])["urgent"])
        self.service.run_next_investigation()
        self.assertEqual(self.service.get_event(urgent["event_id"])["investigation_queue"]["status"], "DONE")
        self.assertEqual(self.service.get_event(routine["event_id"])["investigation_queue"]["status"], "QUEUED")

    def test_citizen_can_explicitly_request_urgent_triage(self):
        result = self.service.submit_report({
            "issue_type": "其他", "location": "测试路口", "description": "现场情况需要进一步核查。",
            "confirmed": True, "urgent": True, "idempotency_key": str(uuid.uuid4()),
        }, "市民")
        self.assertTrue(result["urgent"])
        self.assertIsNotNone(self.service.get_event(result["event_id"])["escalation"])

    def test_preflight_revokes_approved_plan_when_trigger_source_changes(self):
        for change in ("disabled", "expired", "recovered"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                db = Database(Path(directory) / "approval.sqlite3")
                now = datetime.now(timezone.utc)
                payload = {"shanghai_air_live": True, "shanghai_air_observed_at": now.isoformat(),
                           "china_aqi": 125, "air_live": False, "weather_live": False}
                service = CitySenseService(db, live_fetcher=lambda: payload)
                service.refresh_data("采集")
                event = next(item for item in service.list_events() if item["metric"] == "china_aqi")
                detail = service.investigate(event["id"], "operator:qa")
                plan = detail["plans"][0]
                request = {"plan_id": plan["id"], "expected_version": plan["version"]}
                service.decide_plan(event["id"], plan["id"], {**request, "decision": "APPROVE"}, "reviewer:qa")
                if change == "disabled":
                    service.update_source("shanghai-air", {"enabled": False, "reason": "测试来源撤销"}, "admin:qa")
                elif change == "expired":
                    with db.transaction() as conn:
                        conn.execute("UPDATE observations SET observed_at=? WHERE id=?",
                                     ((now - timedelta(hours=5)).isoformat(), detail["source_observation_id"]))
                else:
                    payload.update(china_aqi=65, shanghai_air_observed_at=(now + timedelta(seconds=2)).isoformat())
                    service.refresh_data("采集")
                with self.assertRaises(ServiceError) as error:
                    service.execute_approved_plan(event["id"], request, "operator:qa", staff_approved=True)
                self.assertEqual(error.exception.status, 409)
                result = service.get_event(event["id"])
                self.assertEqual(result["plans"][0]["status"], "SUPERSEDED")
                self.assertEqual(result["work_orders"], [])
                self.assertEqual(result["actions"], [])
                self.assertEqual(service.public_alerts(citizen=True), [])
                if change == "disabled":
                    service.update_source("shanghai-air", {"enabled": True, "reason": "测试恢复观测源"}, "admin:qa")
                    with self.assertRaises(ServiceError):
                        service.execute_approved_plan(event["id"], request, "operator:qa", staff_approved=True)
                    rebuilt = service.investigate(event["id"], "operator:qa")["plans"][0]
                    self.assertGreater(rebuilt["version"], plan["version"])
                    service.decide_plan(event["id"], rebuilt["id"], {
                        "expected_version": rebuilt["version"], "decision": "APPROVE",
                    }, "reviewer:qa")
                    recovered = service.execute_approved_plan(event["id"], {
                        "plan_id": rebuilt["id"], "expected_version": rebuilt["version"],
                    }, "operator:qa", staff_approved=True)
                    self.assertEqual(len(recovered["event"]["work_orders"]), 1)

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
        signal = next(action["receipt"]["simulation"] for action in result["actions"] if action["action_type"] == "RUN_SIGNAL_SIM")
        self.assertEqual(signal["cycle_seconds"], 90)
        self.assertNotEqual(signal["baseline"]["average_accumulated_delay_seconds"], signal["alternative"]["average_accumulated_delay_seconds"])

        with self.assertRaises(ServiceError):
            self.service.close_event(event["id"], {"note": ""}, "运营演示用户")
        closed = self.service.close_event(event["id"], {"note": "值班人员已核实现场恢复正常。"}, "运营演示用户")
        self.assertEqual(closed["status"], "RESOLVED")

        replay = self.service.execute_approved_plan(event["id"], {"plan_id": plan["id"], "expected_version": plan["version"]}, "运营演示用户")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(len(replay["actions"]), 2)
        self.assertEqual(replay["event"]["status"], "RESOLVED")

    def test_queued_official_alert_waits_for_approval_and_creates_one_work_order(self):
        observed = datetime.now(timezone.utc).isoformat()
        self.service.live_fetcher = lambda: {
            "shanghai_air_live": True, "shanghai_air_observed_at": observed, "china_aqi": 123,
            "air_live": False, "weather_live": False,
        }
        self.service.refresh_data("采集任务")
        event = next(event for event in self.service.list_events() if event["metric"] == "china_aqi")
        self.assertEqual(event["investigation_queue_status"], "QUEUED")
        self.assertEqual(self.service.public_alerts(citizen=True), [])

        service = CitySenseService(Database(self.db.path))
        self.assertTrue(service.run_next_investigation())
        self.assertFalse(service.run_next_investigation())
        event = service.get_event(event["id"])
        self.assertEqual(len(event["plans"]), 1)
        self.assertEqual(event["investigation_queue"]["status"], "DONE")
        self.assertTrue(event["investigation"]["trace"][0]["available"])
        self.assertEqual(event["investigation"]["assessment"]["trigger"], "规则命中当前观测，实际影响仍需核验。")
        self.assertTrue(event["escalation"]["reason"])
        self.assertEqual(service.claim_escalation(event["id"], "值班人员")["escalation"]["assigned_to"], "值班人员")

        plan = event["plans"][0]
        request = {"plan_id": plan["id"], "expected_version": plan["version"]}
        with self.assertRaises(ServiceError):
            service.execute_approved_plan(event["id"], request, "值班人员")
        service.decide_plan(event["id"], plan["id"], {"decision": "APPROVE", "expected_version": plan["version"]}, "值班人员")
        self.assertEqual(service.public_alerts(citizen=True), [])
        first = service.execute_approved_plan(event["id"], request, "值班人员")["event"]
        replay = service.execute_approved_plan(event["id"], request, "值班人员")["event"]
        self.assertEqual(len(first["work_orders"]), 1)
        self.assertEqual(first["work_orders"], replay["work_orders"])
        self.assertEqual(service.public_alerts(citizen=True)[0]["id"], event["id"])
        self.assertEqual(service.close_event(event["id"], {"note": "值班人员已核实现场恢复正常。"}, "值班人员")["work_orders"][0]["status"], "RESOLVED")
        self.assertEqual(service.public_alerts(citizen=True), [])

    def test_investigation_with_disabled_source_records_the_gap(self):
        self.service.update_source("citysense-mock-traffic", {
            "enabled": False, "reason": "演练来源不可用",
        }, "管理员演示用户")
        self.service.update_strategy({
            "allow_simulated_evidence": False, "reason": "演练排除模拟数据",
        }, "管理员演示用户")
        event = self.service.investigate("evt-traffic-2402", "运营演示用户")
        assessment = event["investigation"]["assessment"]
        self.assertIn("来源已停用", assessment["trigger"])
        self.assertIn("核对触发记录", assessment["missing_checks"])
        self.assertEqual(event["evidence"], [])
        self.assertIn("请人工核查", event["escalation"]["reason"])
        self.assertEqual(event["plans"][0]["status"], "PENDING_APPROVAL")
        self.assertEqual(event["actions"], [])
        self.assertEqual(self.service.public_alerts(citizen=True), [])

    def test_cause_hypothesis_uses_timed_evidence_and_keeps_human_verification_separate(self):
        now = datetime.now(timezone.utc)
        self.service.live_fetcher = lambda: {
            "shanghai_air_live": True, "shanghai_air_observed_at": now.isoformat(), "china_aqi": 130,
            "air_live": False, "weather_live": True, "weather_observed_at": now.isoformat(), "wind_speed_10m": 1.5,
        }
        self.service.refresh_data("采集任务")
        event = next(row for row in self.service.list_events() if row["metric"] == "china_aqi")
        detail = self.service.investigate(event["id"], "operator:test")
        investigation = detail["investigation"]
        hypothesis, = investigation["assessment"]["hypotheses"]
        self.assertIn("风弱", hypothesis["title"])
        self.assertFalse(hypothesis["simulated"])
        self.assertIn(hypothesis["evidence_id"], {row["id"] for row in detail["evidence"]})
        self.assertEqual(investigation["cause_verifications"], [])

        payload = {"investigation_id": investigation["id"], "outcome": "CONFIRMED", "cause": "现场发现施工扬尘",
                   "source_type": "OPERATOR_RECORD", "source_ref": "FIELD-AQ-001",
                   "explanation": "现场记录确认同期施工扬尘，并对比了周边站点变化。"}
        verified = self.service.record_cause_verification(event["id"], payload, "operator:test", demo=True)
        verification, = verified["investigation"]["cause_verifications"]
        self.assertTrue(verification["exercise"])
        self.assertEqual(verification["source_ref"], "FIELD-AQ-001")
        self.assertEqual(verified["plans"][0]["status"], "PENDING_APPROVAL")
        self.assertEqual(verified["actions"], [])
        with self.db.transaction() as conn:
            older = (now - timedelta(minutes=90)).isoformat()
            conn.execute("UPDATE observations SET observed_at=? WHERE metric='wind_speed_10m'", (older,))
        latest = self.service.investigate(event["id"], "operator:test")
        self.assertEqual(latest["investigation"]["assessment"]["hypotheses"], [])
        with self.assertRaises(ServiceError) as error:
            self.service.record_cause_verification(event["id"], payload, "operator:test", demo=True)
        self.assertEqual(error.exception.status, 409)

    def test_restore_preserves_report_tracking_and_work_order(self):
        with patch.dict(os.environ):
            os.environ.pop("CITYSENSE_REPORT_KEY", None)
            dedicated_path = self.db.path.with_name("backup-drill.sqlite3")
            original = CitySenseService(Database(dedicated_path))
            report = original.submit_report({
                "issue_type": "道路设施", "description": "课程演练中标记一处人行道路面破损。",
                "location": "徐汇区试点路口", "confirmed": True, "idempotency_key": str(uuid.uuid4()),
            }, "市民演示用户")
            event = original.investigate(report["event_id"], "运营演示用户")
            plan = event["plans"][0]
            request = {"plan_id": plan["id"], "expected_version": plan["version"]}
            original.decide_plan(event["id"], plan["id"], {
                "decision": "APPROVE", "expected_version": plan["version"],
            }, "运营演示用户")
            result = original.execute_approved_plan(event["id"], request, "运营演示用户")
            original.close_event(event["id"], {"note": "演练现场核验已完成。"}, "运营演示用户")
            before = original.get_report(report["tracking_code"])

            restored_path = dedicated_path.with_name("restored.sqlite3")
            with original.db.reader() as source, closing(sqlite3.connect(restored_path)) as target:
                source.backup(target)
                self.assertEqual(target.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            shutil.copyfile(
                dedicated_path.with_suffix(".sqlite3.report-key"),
                restored_path.with_suffix(".sqlite3.report-key"),
            )
            restored = CitySenseService(Database(restored_path))
            self.assertEqual(restored.get_report(report["tracking_code"]), before)
            self.assertEqual(restored.get_event(event["id"])["investigation"]["assessment"],
                             event["investigation"]["assessment"])
            replay = restored.execute_approved_plan(event["id"], request, "运营演示用户")
            self.assertTrue(replay["idempotent_replay"])
            self.assertEqual(replay["event"]["work_orders"][0]["id"], result["event"]["work_orders"][0]["id"])

    def test_open_history_limits_metrics_and_exposes_simulation_flag(self):
        self.service.refresh_mock_resources("演练")
        self.service.refresh_mock_resources("演练")
        history = self.service.observation_history("resource_occupancy", public=True)
        self.assertTrue(history["simulated"])
        self.assertTrue(history["points"])
        self.assertTrue(all(set(point) == {"hour", "average", "samples", "unit"} for point in history["points"]))
        with self.db.reader() as conn:
            mock_points = conn.execute("SELECT COUNT(*) FROM observations WHERE id LIKE 'mock-%'").fetchone()[0]
        self.assertEqual(mock_points, 6)
        noise = self.service.observation_history("noise_level", public=True)
        self.assertTrue(noise["simulated"])
        self.assertEqual(noise["points"][0]["unit"], "分贝")

    def test_fixture_asset_and_external_receipt_follow_the_local_work_order(self):
        service = CitySenseService(self.db, service_stub=True)
        report = service.submit_report({
            "issue_type": "照明设施", "location": "榆湾路口", "description": "东侧路灯暂时无法点亮。",
            "confirmed": True, "idempotency_key": str(uuid.uuid4()),
        }, "市民")
        event = service.investigate(report["event_id"], "运营")
        evidence, = [item for item in event["evidence"] if item["source_ref"] == "XH-LT-014"]
        self.assertTrue(evidence["simulated"])
        plan = event["plans"][0]
        form = {"expected_version": plan["version"], "plan_id": plan["id"]}
        service.decide_plan(event["id"], plan["id"], {**form, "decision": "APPROVE"}, "运营")
        action = service.execute_approved_plan(event["id"], form, "运营")["actions"][0]
        external = action["receipt"]["external_work_order"]
        self.assertEqual(external["status"], "ACCEPTED")
        self.assertTrue(external["reference"].startswith("STUB-XH-"))
        repeated = service.execute_approved_plan(event["id"], form, "运营")
        self.assertEqual(repeated["actions"][0]["receipt"]["external_work_order"], external)
        closed = service.close_event(event["id"], {"note": "已核对路灯并确认恢复点亮。"}, "运营")
        self.assertEqual(closed["actions"][0]["receipt"]["external_work_order"]["status"], "CLOSED")
        self.assertEqual(service.get_report(report["tracking_code"])["status"], "RESOLVED")

    def test_traffic_incident_fixture_adds_evidence_only_for_an_enabled_simulated_source(self):
        service = CitySenseService(self.db, service_stub=True)
        event = service.investigate("evt-traffic-2402", "运营")
        hypothesis, = [item for item in event["investigation"]["assessment"]["hypotheses"]
                      if item["simulated"] and "施工" in item["title"]]
        evidence, = [item for item in event["evidence"] if item["id"] == hypothesis["evidence_id"]]
        self.assertEqual(evidence["source_ref"], "XH-RD-WORK-01")
        self.assertTrue(evidence["simulated"])
        simulated = service.simulate_observation({"metric": "congestion_index", "value": 88, "road": "青杉路"}, "运营")
        incident = service.investigate(simulated["event"]["id"], "运营")
        self.assertIn("XH-RD-INC-01", {item["source_ref"] for item in incident["evidence"]})
        service.update_source("citysense-permit-fixture", {"enabled": False, "reason": "停用静态样例"}, "管理员")
        detail = service.investigate("evt-traffic-2402", "运营")
        self.assertNotIn(evidence["source_ref"], {item["source_ref"] for item in detail["evidence"]})
        for private_metric in ("china_aqi", "traffic_slow_share", "citizen_report"):
            with self.assertRaises(ServiceError):
                self.service.observation_history(private_metric, public=True)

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

    def test_staff_review_binds_different_reviewer_and_plan_contents(self):
        event = self.service.get_event("evt-aqi-2401")
        original = event["plans"][0]
        modified = self.service.decide_plan(event["id"], original["id"], {
            "decision": "MODIFY", "expected_version": original["version"],
            "modification": {"title": "重新检查环境观测", "summary": "请核对发布时间和现场数据。"},
        }, "reviewer:first")
        plan = modified["plans"][0]
        approval = {"decision": "APPROVE", "expected_version": plan["version"]}
        with self.assertRaises(ServiceError) as error:
            self.service.decide_plan(event["id"], plan["id"], approval, "reviewer:first")
        self.assertEqual(error.exception.status, 403)
        self.service.decide_plan(event["id"], plan["id"], approval, "reviewer:second")
        execution = {"plan_id": plan["id"], "expected_version": plan["version"]}
        with self.db.transaction() as conn:
            conn.execute("UPDATE plans SET summary='审批后内容变化' WHERE id=?", (plan["id"],))
        with self.assertRaises(ServiceError) as error:
            self.service.execute_approved_plan(event["id"], execution, "operator:test", staff_approved=True)
        self.assertIn("审批记录不符", str(error.exception))

    def test_citizen_report_requires_confirmation_and_deduplicates(self):
        payload = {
            "issue_type": "道路设施",
            "description": "路口行人信号灯不亮，请安排检查。",
            "location": "漕溪路与田林路路口",
            "confirmed": True,
            "idempotency_key": str(uuid.uuid4()),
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
