from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime
from functools import cached_property
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlparse

from citysense.city_data import LOCAL_TZ
from citysense.db import Database
from citysense.live_services import ROUTE_ENDPOINTS
from citysense.mock_data import course_traffic_snapshot, course_weather_and_air
from citysense.service import CitySenseService, ServiceError, OPEN_METRICS
from citysense.staff_auth import COOKIE, SESSION_SECONDS, StaffAuth


ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
PORT = int(os.environ.get("CITYSENSE_PORT", "8000"))
HOST = os.environ.get("CITYSENSE_HOST", "127.0.0.1")
PUBLIC_ORIGIN = os.environ.get("CITYSENSE_PUBLIC_ORIGIN", "").strip().rstrip("/")
SERVICE_STUB = os.environ.get("CITYSENSE_SERVICE_STUB", "0" if PUBLIC_ORIGIN else "1") == "1"
COURSE_MODE = os.environ.get("CITYSENSE_COURSE_MODE") == "1" and not PUBLIC_ORIGIN and HOST in {"127.0.0.1", "localhost"}
service = CitySenseService(Database(), service_stub=SERVICE_STUB)
staff_auth = StaffAuth(service.db)
with service.db.reader() as identity_db:
    has_staff_accounts = bool(identity_db.execute("SELECT 1 FROM staff_accounts LIMIT 1").fetchone())
STAFF_MODE = os.environ.get("CITYSENSE_STAFF_AUTH") == "1" or has_staff_accounts
STAFF_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
if PUBLIC_ORIGIN:
    parsed_origin = urlparse(PUBLIC_ORIGIN)
    if (not STAFF_MODE or parsed_origin.scheme != "https" or not parsed_origin.hostname or
            parsed_origin.username or parsed_origin.password or parsed_origin.path or parsed_origin.query or parsed_origin.fragment):
        raise SystemExit("A public origin requires staff authentication and an HTTPS origin without a path.")
    STAFF_ORIGINS = {PUBLIC_ORIGIN}


def poll_interval_seconds() -> int:
    try:
        interval = int(os.environ.get("CITYSENSE_POLL_SECONDS", "600"))
    except ValueError:
        interval = 600
    if interval <= 0:
        return 0
    return min(max(interval, 60), 86400)


def monitor_data(interval: int) -> None:
    while True:
        try:
            service.refresh_data("定时数据监测")
            service.refresh_traffic("定时路况监测")
            detect_mock = os.environ.get("CITYSENSE_MOCK_SERIES") == "1"
            if SERVICE_STUB or detect_mock:
                service.refresh_mock_resources("定时数据桩", detect_events=detect_mock)
        except Exception as exc:
            print(f"Background refresh failed: {type(exc).__name__}: {exc}")
        time.sleep(interval)


def monitor_investigations() -> None:
    while True:
        try:
            if service.run_next_investigation():
                continue
        except Exception as exc:
            print(f"Investigation worker failure: {type(exc).__name__}")
        time.sleep(2)


def monitor_model_planning() -> None:
    while True:
        try:
            if service.run_next_model_plan():
                continue
        except Exception as exc:
            print(f"Planning worker failure: {type(exc).__name__}")
        time.sleep(0.5)


class Handler(BaseHTTPRequestHandler):
    server_version = "CitySenseMVP/1.0"
    report_lookup_attempts = defaultdict(deque)

    def log_message(self, fmt: str, *args) -> None:
        message = fmt % args
        message = re.sub(r"(/api/reports/)[^\s?]+", r"\1[redacted]", message)
        print(f"[{self.log_date_time_string()}] {self.address_string()} {message}")

    def _allow_report_lookup(self) -> bool:
        now = time.monotonic()
        attempts = self.report_lookup_attempts[self.client_address[0]]
        while attempts and now - attempts[0] >= 60:
            attempts.popleft()
        if len(attempts) >= 20:
            return False
        attempts.append(now)
        return True

    def _json(self, status: int, value: dict | list, *, cookie: str | None = None) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> dict:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            raise ServiceError("请求长度无效。")
        if length < 0 or length > 1_000_000:
            raise ServiceError("请求内容过大。", 413)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ServiceError("请求必须是有效 JSON。")
        if not isinstance(body, dict):
            raise ServiceError("请求内容必须是 JSON 对象。")
        return body

    def _role(self) -> str:
        if self._staff_mode:
            return self._staff["role"] if self._staff else "citizen"
        role = self.headers.get("X-Demo-Role", "citizen").strip().lower()
        if role not in {"citizen", "operator", "reviewer", "admin"}:
            return "citizen"
        return role

    @cached_property
    def _staff_mode(self) -> bool:
        if COURSE_MODE:
            return False
        if STAFF_MODE:
            return True
        with service.db.reader() as conn:
            return bool(conn.execute("SELECT 1 FROM staff_accounts LIMIT 1").fetchone())

    @cached_property
    def _session_token(self) -> str:
        value = SimpleCookie()
        try:
            value.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return value[COOKIE].value if COOKIE in value else ""

    @cached_property
    def _staff(self) -> dict | None:
        return staff_auth.session(self._session_token) if self._staff_mode else None

    def _actor(self) -> str:
        if self._staff:
            return f"{self._staff['role']}:{self._staff['username']}"
        if self._staff_mode:
            return "匿名市民"
        return {"citizen": "市民", "operator": "运营", "reviewer": "审批员", "admin": "管理员"}[self._role()] + "演示用户"

    def _check_origin(self) -> None:
        if not (self._staff_mode or COURSE_MODE):
            return
        host = self.headers.get("Host", "")
        if host not in {urlparse(origin).netloc for origin in STAFF_ORIGINS}:
            raise ServiceError("请求地址与站点配置不一致。", 403)
        if self.command in {"POST", "PATCH"}:
            if self.headers.get("Origin") not in STAFF_ORIGINS:
                raise ServiceError("请从 CitySense 页面发起操作。", 403)
            if self._staff and urlparse(self.path).path.rstrip("/") != "/api/auth/login":
                csrf = self.headers.get("X-CitySense-CSRF", "")
                if not csrf.isascii() or not compare_digest(self._staff["csrf"], csrf):
                    raise ServiceError("操作校验已失效，请刷新页面。", 403)

    @staticmethod
    def _cookie(token: str, age: int) -> str:
        flags = "; Secure" if PUBLIC_ORIGIN else ""
        return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{flags}"

    def _require(self, *roles: str) -> str:
        role = self._role()
        if role not in roles:
            if self._staff_mode and not self._staff:
                raise ServiceError("请先登录工作人员账号。", 401)
            raise ServiceError("当前账号无权执行此操作。", 403)
        return role

    def _static(self, path: str) -> None:
        requested = unquote(path.split("?", 1)[0])
        if requested in {"", "/"}:
            requested = "/index.html"
        target = (PUBLIC / requested.lstrip("/")).resolve()
        if not target.is_relative_to(PUBLIC.resolve()) or not target.is_file():
            self._json(404, {"error": "资源不存在。"})
            return
        content = target.read_bytes()
        content_type, _ = mimetypes.guess_type(target.name)
        if target.suffix == ".js":
            content_type = "text/javascript"
        elif target.suffix == ".webmanifest":
            content_type = "application/manifest+json"
        self.send_response(200)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            self._check_origin()
            if not path.startswith("/api/"):
                self._static(path)
                return
            if path == "/api/health":
                return self._json(200, {"status": "ok", "mode": "staff-pilot" if self._staff_mode else "local-demo"})
            if path == "/api/auth/session":
                return self._json(200, {"mode": "staff" if self._staff_mode else "demo", "account": self._staff,
                                        "course": COURSE_MODE})
            if path == "/api/bootstrap":
                snapshot = service.bootstrap()
                role = self._role()
                if self._staff_mode:
                    snapshot["access_role"] = role
                if role == "citizen":
                    if COURSE_MODE:
                        example = course_weather_and_air(datetime.now(LOCAL_TZ))
                        snapshot["live_weather"] = example["weather"]
                        snapshot["course_air"] = example["air"]
                        snapshot["forecast"] = example["forecast"]
                    else:
                        snapshot["live_weather"] = service.live_services.current_weather()
                    traffic_enabled = SERVICE_STUB and any(
                        row["id"] == "citysense-mock-traffic" and row["enabled"] for row in snapshot["sources"]
                    )
                    if traffic_enabled:
                        snapshot["course_traffic"] = course_traffic_snapshot(datetime.now(LOCAL_TZ))
                    if COURSE_MODE:
                        snapshot["course_traffic_enabled"] = traffic_enabled
                    snapshot["events"] = []
                    snapshot["rules"] = []
                    snapshot["sources"] = []
                    snapshot["stats"] = {}
                    snapshot["tools"] = []
                    snapshot["alerts"] = service.public_alerts(citizen=True, course_mode=COURSE_MODE)
                    snapshot.pop("strategy", None)
                    snapshot.pop("config_version", None)
                    snapshot.pop("config_changes", None)
                elif role == "admin":
                    snapshot["events"] = []
                elif role == "reviewer":
                    snapshot.pop("config_changes", None)
                    snapshot["sources"] = []
                    snapshot["stats"] = {}
                return self._json(200, snapshot)
            if path == "/api/events":
                self._require("operator", "reviewer")
                return self._json(200, {"events": service.list_events()})
            if path == "/api/open/v1":
                return self._json(200, {
                    "series": [{"metric": metric, "url": f"/api/open/v1/{metric}", "source": source}
                               for metric, source in OPEN_METRICS.items()],
                    "period_hours": 24,
                    "time_zone": "Asia/Shanghai",
                })
            if path.startswith("/api/open/v1/"):
                return self._json(200, service.observation_history(path.removeprefix("/api/open/v1/"), public=True))
            if path.startswith("/api/operations/history/"):
                self._require("operator", "reviewer")
                return self._json(200, service.observation_history(path.removeprefix("/api/operations/history/")))
            if path.startswith("/api/events/"):
                role = self._require("operator", "reviewer")
                event = service.get_event(path.split("/")[3])
                if role == "reviewer":
                    event.pop("report", None)
                return self._json(200, event)
            if path == "/api/audits":
                self._require("operator")
                return self._json(200, {"audits": service.list_audits()})
            if path == "/api/reports":
                self._require("operator")
                return self._json(200, {"reports": service.list_reports()})
            if path.startswith("/api/reports/"):
                raise ServiceError("请使用安全的报修进度查询接口。", 410)
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception:
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        try:
            self._check_origin()
            body = self._body()
            if self._staff_mode and path == "/api/auth/login":
                username = str(body.get("username", "")).strip().lower()
                password = body.get("password")
                if not isinstance(password, str) or not staff_auth.allow_login(self.client_address[0], username):
                    raise ServiceError("暂时无法登录，请稍后重试。", 429)
                result = staff_auth.login(username, password, self._session_token)
                if result is None:
                    raise ServiceError("账号或密码无效。", 401)
                token, account = result
                return self._json(200, {"mode": "staff", "account": account}, cookie=self._cookie(token, SESSION_SECONDS))
            if self._staff_mode and path == "/api/auth/logout":
                staff_auth.revoke(self._session_token)
                return self._json(200, {"mode": "staff", "account": None}, cookie=self._cookie("", 0))
            role = self._role()
            actor = self._actor()
            if path == "/api/citizen/query":
                self._require("citizen", "operator", "reviewer", "admin")
                return self._json(200, service.query_city(
                    str(body.get("question", "")), citizen=role == "citizen",
                    service_stub=SERVICE_STUB, course_mode=COURSE_MODE,
                ))
            if path == "/api/citizen/trip":
                mode = str(body.get("mode", ""))
                origin, destination = (str(body.get(field, "")).strip() for field in ("origin", "destination"))
                if mode not in ROUTE_ENDPOINTS or not all(1 <= len(name) <= 60 for name in (origin, destination)):
                    raise ServiceError("请填写上海的公共地点并选择出行方式。")
                if any(service._contains_sensitive_identifier(name) for name in (origin, destination)):
                    raise ServiceError("请填写公共地点名称，避免输入联系方式或证件号码。")
                return self._json(200, service.live_services.trip(origin, destination, mode, service_stub=SERVICE_STUB))
            if path == "/api/reports":
                self._require("citizen")
                return self._json(201, service.submit_report(body, actor))
            if path in {"/api/reports/lookup", "/api/reports/supplement"}:
                if not self._allow_report_lookup():
                    raise ServiceError("查询次数过多，请稍后重试。", 429)
                if path == "/api/reports/supplement":
                    self._require("citizen")
                    return self._json(200, service.supplement_report(body, actor))
                return self._json(200, service.lookup_report(str(body.get("tracking_code", ""))))
            if path == "/api/data/refresh":
                self._require("operator")
                readings = service.refresh_data(actor)
                service.refresh_traffic(actor)
                detect_mock = os.environ.get("CITYSENSE_MOCK_SERIES") == "1"
                if SERVICE_STUB or detect_mock:
                    service.refresh_mock_resources(actor, detect_events=detect_mock)
                return self._json(200, readings)
            if path == "/api/operations/simulate":
                self._require("operator")
                return self._json(201, service.simulate_observation(body, actor))

            parts = path.split("/")
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "investigations":
                self._require("operator")
                expected_version = body.get("expected_plan_version")
                if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
                    raise ServiceError("方案版本号无效。")
                return self._json(201, service.investigate(parts[3], actor, expected_plan_version=expected_version))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "cause-verifications":
                self._require("operator")
                return self._json(201, service.record_cause_verification(parts[3], body, actor, demo=not self._staff_mode))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] in {"request-details", "repair-result"}:
                self._require("operator")
                if parts[4] == "request-details":
                    return self._json(200, service.request_report_details(parts[3], body, actor))
                return self._json(200, service.record_repair_result(parts[3], body, actor))
            if len(parts) == 7 and parts[:3] == ["", "api", "events"] and parts[4] == "plans" and parts[6] == "decision":
                role = self._require("reviewer") if self._staff_mode or COURSE_MODE else self._require("operator", "reviewer")
                result = service.decide_plan(parts[3], parts[5], body, actor)
                if role == "reviewer":
                    result.pop("report", None)
                return self._json(200, result)
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "actions":
                self._require("operator")
                return self._json(200, service.execute_approved_plan(
                    parts[3], body, actor, staff_approved=self._staff_mode, course_mode=COURSE_MODE,
                ))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "closure":
                self._require("operator")
                return self._json(200, service.close_event(parts[3], body, actor))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "escalation":
                self._require("operator")
                return self._json(200, service.claim_escalation(parts[3], actor))
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception as exc:
            print(f"Request failure: {type(exc).__name__}: {exc}")
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})

    def do_PATCH(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        try:
            self._check_origin()
            body = self._body()
            self._require("admin")
            prefix = "/api/admin/rules/"
            if path.startswith(prefix):
                rule_id = path[len(prefix):]
                return self._json(200, service.update_rule(rule_id, body, self._actor()))
            source_prefix = "/api/admin/sources/"
            if path.startswith(source_prefix):
                source_id = path[len(source_prefix):]
                return self._json(200, service.update_source(source_id, body, self._actor()))
            tool_prefix = "/api/admin/tools/"
            if path.startswith(tool_prefix):
                tool_id = path[len(tool_prefix):]
                return self._json(200, service.update_tool(tool_id, body, self._actor()))
            if path == "/api/admin/strategy":
                return self._json(200, service.update_strategy(body, self._actor()))
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception as exc:
            print(f"Request failure: {type(exc).__name__}: {exc}")
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})


if __name__ == "__main__":
    if HOST not in {"127.0.0.1", "localhost"}:
        raise SystemExit("This demo has no real authentication and can only bind to localhost.")
    if SERVICE_STUB:
        service.refresh_mock_resources("初始化观测桩", backfill=True, detect_events=False)
    interval = poll_interval_seconds()
    if interval:
        Thread(target=monitor_data, args=(interval,), daemon=True, name="citysense-refresh").start()
    Thread(target=monitor_investigations, daemon=True, name="citysense-investigations").start()
    if service.planning_enabled:
        Thread(target=monitor_model_planning, daemon=True, name="citysense-model-planning").start()
    print(f"CitySense MVP running at http://{HOST}:{PORT}")
    print(f"SQLite database: {Database().path}")
    print(f"Background refresh interval: {interval or 'disabled'} seconds")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
