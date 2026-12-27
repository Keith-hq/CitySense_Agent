import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from citysense.db import Database
from citysense.service import CitySenseService
from citysense.staff_auth import ACCOUNT_TABLE, SESSION_TABLE, StaffAuth


class AccountMigrationTests(unittest.TestCase):
    def test_existing_staff_sessions_survive_citizen_account_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(ACCOUNT_TABLE.format(table="staff_accounts").replace("'citizen',", ""))
                conn.execute(SESSION_TABLE.format(table="staff_sessions", accounts="staff_accounts"))
                conn.execute("INSERT INTO staff_accounts VALUES('old-operator','operator',x'00',x'01',1)")
                conn.execute("INSERT INTO staff_sessions VALUES(x'02','old-operator','saved-csrf','2099-01-01')")
            database = Database(path)
            auth = StaffAuth(database)
            auth.set_account("new-citizen", "citizen", "test-password-only-for-migration")
            with database.reader() as conn:
                session = conn.execute("SELECT username,csrf FROM staff_sessions").fetchone()
                self.assertEqual(tuple(session), ("old-operator", "saved-csrf"))
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual({row["role"] for row in auth.list_accounts()}, {"operator", "citizen"})


class CitySenseHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.db_path = str(Path(cls.temp_dir.name) / "http.sqlite3")
        old_path = os.environ.get("CITYSENSE_DB_PATH")
        os.environ["CITYSENSE_DB_PATH"] = cls.db_path
        try:
            import server as app_server
        finally:
            if old_path is None:
                os.environ.pop("CITYSENSE_DB_PATH", None)
            else:
                os.environ["CITYSENSE_DB_PATH"] = old_path
        cls.app_server = app_server
        app_server.service = CitySenseService(Database(cls.db_path), live_fetcher=lambda: {"live": False})
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), app_server.Handler)
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.mode = patch.multiple(app_server, STAFF_MODE=False, COURSE_MODE=True, STAFF_ORIGINS={cls.base_url})
        cls.mode.start()
        cls.addClassCleanup(cls.mode.stop)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)
        cls.temp_dir.cleanup()

    def request(self, path, role="citizen", method="GET", body=None):
        payload = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
        request = urllib.request.Request(
            self.base_url + path,
            data=payload,
            method=method,
            headers={"X-Demo-Role": role, "Content-Type": "application/json", "Origin": self.base_url},
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, response.headers.get("Content-Type"), response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Content-Type"), error.read()

    def test_static_entry_and_health(self):
        status, content_type, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn(b"CitySense", body)
        status, _, body = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_service_stub_works_in_staff_mode_and_respects_the_server_setting(self):
        with patch.object(self.app_server, "STAFF_MODE", True), patch.object(
            self.app_server, "STAFF_ORIGINS", {self.base_url}
        ), patch.object(
            self.app_server.service.live_services, "transit_url", ""
        ):
            request = urllib.request.Request(
                self.base_url + "/api/citizen/query",
                data=json.dumps({"question": "公交到站", "service_stub": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": self.base_url},
            )
            with patch.object(self.app_server, "SERVICE_STUB", True), urllib.request.urlopen(request, timeout=3) as response:
                query = json.load(response)
                self.assertEqual(query["simulated_topics"], ["bus_arrivals"])
                self.assertEqual(query["live_coverage"], [])
            with patch.object(self.app_server, "SERVICE_STUB", False), urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(json.load(response)["simulated_topics"], [])

    def test_bootstrap_respects_role_boundaries(self):
        status, _, body = self.request("/api/bootstrap", role="citizen")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["events"], [])
        self.assertEqual(data["rules"], [])
        self.assertTrue(data["observations"])

        status, _, body = self.request("/api/bootstrap", role="operator")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["events"])

        status, _, body = self.request("/api/bootstrap", role="admin")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["events"], [])
        self.assertTrue(data["tools"])
        self.assertTrue(data["strategy"]["human_approval_required"])
        self.assertIn("config_changes", data)

    def test_operator_routes_reject_citizen_role(self):
        status, _, _ = self.request("/api/events", role="citizen")
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/events/evt-aqi-2401", role="citizen")
        self.assertEqual(status, 403)
        status, _, body = self.request("/api/operations/simulate", role="citizen", method="POST", body={"metric": "european_aqi", "value": 160})
        self.assertEqual(status, 403)
        self.assertIn("无权", json.loads(body)["error"])
        status, _, _ = self.request("/api/events/evt-aqi-2401/closure", role="citizen", method="POST", body={"note": "现场已经核验"})
        self.assertEqual(status, 403)

    def test_report_lifecycle_is_trackable_without_exposing_contact(self):
        status, _, body = self.request(
            "/api/reports",
            role="citizen",
            method="POST",
            body={
                "issue_type": "道路设施",
                "description": "路口信号灯不亮，请安排检查。",
                "location": "漕溪路测试路口",
                "confirmed": True,
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(status, 201)
        report = json.loads(body)

        status, _, body = self.request("/api/reports/lookup", method="POST", body={"tracking_code": report["tracking_code"]})
        self.assertEqual(status, 200)
        progress = json.loads(body)
        self.assertEqual(progress["status"], "RECEIVED")
        self.assertNotIn("contact", progress)
        self.assertNotIn("description", progress)

        status, _, body = self.request(
            f"/api/events/{report['event_id']}/investigations",
            role="operator",
            method="POST",
        )
        self.assertEqual(status, 201)
        event = json.loads(body)
        plan = event["plans"][0]
        self.assertIn("报修", plan["title"])
        self.assertEqual(plan["actions"][0]["target"], "道路养护组")
        self.assertEqual(event["evidence"][0]["source_name"], "市民报修记录")
        status, _, body = self.request(
            f"/api/events/{report['event_id']}/plans/{plan['id']}/decision",
            role="reviewer",
            method="POST",
            body={"decision": "APPROVE", "expected_version": plan["version"]},
        )
        self.assertEqual(status, 200)
        status, _, body = self.request(
            f"/api/events/{report['event_id']}/actions",
            role="operator",
            method="POST",
            body={"plan_id": plan["id"], "expected_version": plan["version"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["event"]["status"], "SIMULATED_COMPLETE")

        status, _, body = self.request("/api/reports/lookup", method="POST", body={"tracking_code": report["tracking_code"]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "IN_PROGRESS")

        status, _, body = self.request(
            f"/api/events/{report['event_id']}/closure",
            role="operator",
            method="POST",
            body={"note": "值班人员已核实现场信号灯恢复。"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "RESOLVED")
        status, _, body = self.request("/api/reports/lookup", method="POST", body={"tracking_code": report["tracking_code"]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "RESOLVED")


if __name__ == "__main__":
    unittest.main()
