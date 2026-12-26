"""Local staff identity and revocable browser sessions for the Xuhui pilot."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256, scrypt
from hmac import compare_digest
import json
from secrets import token_bytes, token_hex, token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic
import re


ROLES = ("operator", "reviewer", "admin")
SESSION_SECONDS = 8 * 3600
COOKIE = "citysense_staff"
_login_slots = BoundedSemaphore(2)

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_accounts (
    username TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK(role IN ('operator','reviewer','admin')),
    salt BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS staff_sessions (
    digest BLOB PRIMARY KEY,
    username TEXT NOT NULL REFERENCES staff_accounts(username),
    csrf TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS staff_sessions_account ON staff_sessions(username);
"""


def _password_hash(password: str, salt: bytes) -> bytes:
    return scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3, maxmem=64*1024*1024)


def _digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def _valid_token(token: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", token))


class StaffAuth:
    def __init__(self, database):
        self.db = database
        self.attempts = {}
        self.lock = Lock()

    def set_account(self, username: str, role: str, password: str) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", username) or role not in ROLES:
            raise ValueError("账号须为 3 至 64 位小写字母、数字或 ._-，角色须有效。")
        if not 15 <= len(password) <= 256:
            raise ValueError("密码长度须为 15 至 256 字符。")
        salt = token_bytes(16)
        hashed = _password_hash(password, salt)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO staff_accounts(username,role,salt,password_hash) VALUES(?,?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET role=excluded.role,salt=excluded.salt,"
                "password_hash=excluded.password_hash,active=1",
                (username, role, salt, hashed),
            )
            conn.execute("DELETE FROM staff_sessions WHERE username=?", (username,))
            self._audit_account(conn, "STAFF_ACCOUNT_SET", username, {"role": role})

    def disable_account(self, username: str) -> bool:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM staff_sessions WHERE username=?", (username,))
            updated = conn.execute("UPDATE staff_accounts SET active=0 WHERE username=?", (username,)).rowcount
            if updated:
                self._audit_account(conn, "STAFF_ACCOUNT_DISABLED", username, {})
            return bool(updated)

    def list_accounts(self) -> list[dict]:
        with self.db.reader() as conn:
            return [dict(row) for row in conn.execute("SELECT username,role,active FROM staff_accounts ORDER BY username")]

    @staticmethod
    def _audit_account(conn, action: str, username: str, details: dict) -> None:
        conn.execute(
            "INSERT INTO audits(id,actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?,?)",
            ("audit-" + token_hex(8), "本机账号管理", action, "staff_account", username,
             json.dumps(details), datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )

    def allow_login(self, address: str, username: str) -> bool:
        now = monotonic()
        with self.lock:
            self.attempts = {key: value for key, value in self.attempts.items() if value[1] > now}
            keys = (("address", address), ("account", username[:64]))
            if len(self.attempts) >= 2048 or any(self.attempts.get(key, (0, 0))[0] >= limit for key, limit in zip(keys, (30, 8))):
                return False
            for key in keys:
                count, end = self.attempts.get(key, (0, now + 300))
                self.attempts[key] = (count + 1, end)
            return True

    def login(self, username: str, password: str, old_token: str) -> tuple[str, dict] | None:
        if len(username) > 64 or len(password) > 256 or not _login_slots.acquire(blocking=False):
            return None
        try:
            with self.db.reader() as conn:
                row = conn.execute("SELECT * FROM staff_accounts WHERE username=?", (username,)).fetchone()
            computed = _password_hash(password, row["salt"] if row else bytes(16))
            if row is None or not row["active"] or not compare_digest(computed, row["password_hash"]):
                return None
            token, csrf = token_urlsafe(32), token_urlsafe(32)
            expiry = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_SECONDS)).isoformat()
            with self.db.transaction() as conn:
                current = conn.execute("SELECT * FROM staff_accounts WHERE username=?", (username,)).fetchone()
                if not current or not current["active"] or current["password_hash"] != row["password_hash"] or current["role"] != row["role"]:
                    return None
                conn.execute("DELETE FROM staff_sessions WHERE expires_at<=?", (datetime.now(timezone.utc).isoformat(),))
                if _valid_token(old_token):
                    conn.execute("DELETE FROM staff_sessions WHERE digest=?", (_digest(old_token),))
                conn.execute("INSERT INTO staff_sessions VALUES(?,?,?,?)", (_digest(token), username, csrf, expiry))
            return token, {"username": username, "role": row["role"], "csrf": csrf}
        finally:
            _login_slots.release()

    def session(self, token: str) -> dict | None:
        if not _valid_token(token):
            return None
        with self.db.reader() as conn:
            row = conn.execute(
                "SELECT a.username,a.role,s.csrf FROM staff_sessions s JOIN staff_accounts a USING(username) "
                "WHERE s.digest=? AND s.expires_at>? AND a.active=1",
                (_digest(token), datetime.now(timezone.utc).isoformat()),
            ).fetchone()
        return dict(row) if row else None

    def revoke(self, token: str) -> None:
        if _valid_token(token):
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM staff_sessions WHERE digest=?", (_digest(token),))
