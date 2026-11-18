from __future__ import annotations

import json
import mimetypes
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlparse

from citysense.db import Database
from citysense.service import CitySenseService, ServiceError


ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
PORT = int(os.environ.get("CITYSENSE_PORT", "8000"))
HOST = os.environ.get("CITYSENSE_HOST", "127.0.0.1")
service = CitySenseService(Database())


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
        time.sleep(interval)
        try:
            service.refresh_data("定时数据监测")
        except Exception as exc:
            print(f"Background refresh failed: {type(exc).__name__}: {exc}")


class Handler(BaseHTTPRequestHandler):
    server_version = "CitySenseMVP/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {self.address_string()} {fmt % args}")

    def _json(self, status: int, value: dict | list) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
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
        role = self.headers.get("X-Demo-Role", "citizen").strip().lower()
        if role not in {"citizen", "operator", "admin"}:
            return "citizen"
        return role

    def _require(self, *roles: str) -> str:
        role = self._role()
        if role not in roles:
            raise ServiceError("当前演示角色无权执行此操作。", 403)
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
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            if not path.startswith("/api/"):
                self._static(path)
                return
            if path == "/api/health":
                return self._json(200, {"status": "ok", "mode": "local-demo", "auth": "demo role selector only"})
            if path == "/api/bootstrap":
                snapshot = service.bootstrap()
                if self._role() == "citizen":
                    snapshot["events"] = []
                    snapshot["rules"] = []
                    snapshot["sources"] = []
                    snapshot["stats"] = {}
                return self._json(200, snapshot)
            if path == "/api/events":
                self._require("operator", "admin")
                return self._json(200, {"events": service.list_events()})
            if path.startswith("/api/events/"):
                self._require("operator", "admin")
                return self._json(200, service.get_event(path.split("/")[3]))
            if path == "/api/audits":
                self._require("operator", "admin")
                return self._json(200, {"audits": service.list_audits()})
            if path == "/api/reports":
                self._require("operator", "admin")
                return self._json(200, {"reports": service.list_reports()})
            if path.startswith("/api/reports/"):
                return self._json(200, service.get_report(path.split("/")[3]))
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception:
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        try:
            body = self._body()
            role = self._role()
            actor_names = {"citizen": "市民演示用户", "operator": "运营演示用户", "admin": "管理员演示用户"}
            actor = actor_names[role]
            if path == "/api/citizen/query":
                self._require("citizen", "operator", "admin")
                return self._json(200, service.query_city(str(body.get("question", ""))))
            if path == "/api/reports":
                self._require("citizen")
                return self._json(201, service.submit_report(body, actor))
            if path == "/api/data/refresh":
                self._require("operator", "admin")
                return self._json(200, service.refresh_data(actor))
            if path == "/api/operations/simulate":
                self._require("operator", "admin")
                return self._json(201, service.simulate_observation(body, actor))

            parts = path.split("/")
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "investigations":
                self._require("operator", "admin")
                return self._json(201, service.investigate(parts[3], actor))
            if len(parts) == 7 and parts[:3] == ["", "api", "events"] and parts[4] == "plans" and parts[6] == "decision":
                self._require("operator", "admin")
                return self._json(200, service.decide_plan(parts[3], parts[5], body, actor))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "actions":
                self._require("operator", "admin")
                return self._json(200, service.execute_approved_plan(parts[3], body, actor))
            if len(parts) == 5 and parts[:3] == ["", "api", "events"] and parts[4] == "closure":
                self._require("operator", "admin")
                return self._json(200, service.close_event(parts[3], body, actor))
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception as exc:
            print(f"Request failure: {type(exc).__name__}: {exc}")
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})

    def do_PATCH(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        try:
            body = self._body()
            self._require("admin")
            prefix = "/api/admin/rules/"
            if path.startswith(prefix):
                rule_id = path[len(prefix):]
                return self._json(200, service.update_rule(rule_id, body, "管理员演示用户"))
            raise ServiceError("接口不存在。", 404)
        except ServiceError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception as exc:
            print(f"Request failure: {type(exc).__name__}: {exc}")
            self._json(500, {"error": "服务暂时遇到问题，请查看本地终端日志。"})


if __name__ == "__main__":
    if HOST not in {"127.0.0.1", "localhost"}:
        raise SystemExit("This demo has no real authentication and can only bind to localhost.")
    interval = poll_interval_seconds()
    if interval:
        Thread(target=monitor_data, args=(interval,), daemon=True, name="citysense-refresh").start()
    print(f"CitySense MVP running at http://{HOST}:{PORT}")
    print(f"SQLite database: {Database().path}")
    print(f"Background refresh interval: {interval or 'disabled'} seconds")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
