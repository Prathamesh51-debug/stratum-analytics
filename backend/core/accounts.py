"""Durable local accounts and bearer sessions. HTTP authorization lives in the API."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4


ROLES = frozenset({"admin", "analyst", "viewer"})
PASSWORD_ITERATIONS = 600_000
MAX_AUDIT_EVENTS = 10_000
MAX_AUDIT_DETAIL_BYTES = 16 * 1024
MAX_SESSIONS_PER_USER = 20
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,63}\Z")


def _now():
    return datetime.now(timezone.utc)


def audit(root, event, details=None):
    """Append a bounded audit event, excluding credential-like fields recursively."""
    def scrub(value, depth=0):
        if depth > 12:
            return "[truncated]"
        if isinstance(value, dict):
            return {str(k)[:256]: scrub(v, depth + 1) for k, v in list(value.items())[:100]
                    if not any(word in str(k).lower() for word in ("password", "token", "secret", "authorization", "credential"))}
        if isinstance(value, (list, tuple)):
            return [scrub(item, depth + 1) for item in value[:100]]
        if isinstance(value, str):
            return value[:MAX_AUDIT_DETAIL_BYTES]
        return value if isinstance(value, (int, float, bool, type(None))) else str(value)[:MAX_AUDIT_DETAIL_BYTES]

    folder = Path(root)
    folder.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(folder / "audit.sqlite3", timeout=30)
    try:
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL)")
            payload = json.dumps(scrub(details or {}))
            if len(payload.encode('utf-8')) > MAX_AUDIT_DETAIL_BYTES:
                payload = json.dumps({"truncated": True})
            connection.execute("INSERT INTO events(created_at,event,details) VALUES(?,?,?)",
                               (_now().isoformat(), str(event)[:128], payload))
            connection.execute("DELETE FROM events WHERE id < (SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET ?)",
                               (MAX_AUDIT_EVENTS - 1,))
    finally:
        connection.close()


class AccountStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "accounts.sqlite3"
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    role TEXT NOT NULL CHECK(role IN ('admin','analyst','viewer')),
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    expires_at TEXT NOT NULL);
            """)
            connection.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
            if "disabled" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
            if connection.execute('PRAGMA user_version').fetchone()[0] < 2:
                connection.execute("PRAGMA user_version=2")
        username, password = os.environ.get("EDA_USERNAME"), os.environ.get("EDA_PASSWORD")
        if username and password:
            self.bootstrap(username, password)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _public(row):
        return {key: row[key] for key in ("id", "username", "role", "created_at")} if row else None

    @staticmethod
    def _validate(username, password, role):
        try:
            username.encode('utf-8')
            password.encode('utf-8')
        except (AttributeError, UnicodeError):
            raise ValueError('Username and password must be valid Unicode text.') from None
        if not isinstance(username, str) or not _USERNAME.fullmatch(username):
            raise ValueError("Username must be 3–64 letters, digits, dots, underscores or hyphens, starting with a letter or digit.")
        if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
            raise ValueError("Password must contain 12–1024 characters.")
        if role not in ROLES:
            raise ValueError("Role must be admin, analyst or viewer.")

    @staticmethod
    def _password(password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)

    def bootstrap(self, username, password):
        """Create the explicitly configured first admin, only when there are no users."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return None
            self._validate(username, password, "admin")
            return self._insert(connection, username, password, "admin")

    def _insert(self, connection, username, password, role):
        salt = secrets.token_bytes(32)
        user = {"id": str(uuid4()), "username": username, "role": role, "created_at": _now().isoformat()}
        try:
            connection.execute("INSERT INTO users(id,username,role,salt,password_hash,created_at) VALUES(?,?,?,?,?,?)",
                               (user["id"], username, role, salt, self._password(password, salt), user["created_at"]))
        except sqlite3.IntegrityError as exc:
            raise ValueError("That username already exists.") from exc
        return user

    def create_user(self, username, password, role="analyst"):
        """Privileged operation: callers must enforce the admin role before invoking."""
        self._validate(username, password, role)
        with self._connect() as connection:
            user = self._insert(connection, username, password, role)
        safe_audit(self.root, "user.created", {"user_id": user["id"], "role": role})
        return user

    def register_user(self, username, password, limit=50):
        """Public registration cannot select a role or win an administrator race."""
        self._validate(username, password, 'analyst')
        with self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            count = connection.execute('SELECT COUNT(*) FROM users').fetchone()[0]
            if not count:
                raise ValueError('An administrator must initialize this service before registration opens.')
            if count >= limit:
                raise ValueError('Registration capacity is reached. Contact the workspace administrator.')
            user = self._insert(connection, username, password, 'analyst')
        safe_audit(self.root, 'user.registered', {'user_id': user['id'], 'role': 'analyst'})
        return user

    def authenticate(self, username, password):
        if (not isinstance(username, str) or not 3 <= len(username) <= 64 or
                not isinstance(password, str) or not 1 <= len(password) <= 1024):
            return None
        try:
            password.encode('utf-8')
        except UnicodeError:
            return None
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        # Equal work for unknown accounts avoids an easy username timing oracle.
        derived = self._password(password, row["salt"] if row else b"\0" * 32)
        valid = hmac.compare_digest(derived, row["password_hash"] if row else b"\0" * 32)
        return self._public(row) if row and valid and not row["disabled"] else None

    user_by_basic = authenticate

    def create_session(self, user_id, password=None):
        token = secrets.token_urlsafe(48)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE id=? AND disabled=0", (user_id,)).fetchone()
            if not row:
                raise ValueError("Unknown user.")
            if password is not None and not hmac.compare_digest(self._password(password, row['salt']), row['password_hash']):
                raise ValueError('The password changed while signing in.')
            connection.execute("DELETE FROM sessions WHERE expires_at<=?", (_now().isoformat(),))
            connection.execute("INSERT INTO sessions VALUES(?,?,?)",
                               (digest, user_id, (_now() + timedelta(hours=8)).isoformat()))
            connection.execute("DELETE FROM sessions WHERE user_id=? AND token_hash IN "
                               "(SELECT token_hash FROM sessions WHERE user_id=? ORDER BY expires_at DESC,rowid DESC LIMIT -1 OFFSET ?)",
                               (user_id, user_id, MAX_SESSIONS_PER_USER))
        return token

    def session_user(self, token):
        if not isinstance(token, str) or not token or len(token) > 512:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as connection:
            row = connection.execute("SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0",
                                     (digest, _now().isoformat())).fetchone()
        return self._public(row)

    def revoke_session(self, token):
        if not isinstance(token, str) or len(token) > 512:
            return
        with self._connect() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))

    def list_users(self):
        with self._connect() as connection:
            return [{**self._public(row), "disabled": bool(row["disabled"])} for row in connection.execute("SELECT * FROM users ORDER BY created_at,id")]

    def revoke_all_sessions(self, user_id):
        with self._connect() as connection:
            return connection.execute("DELETE FROM sessions WHERE user_id=?", (user_id,)).rowcount

    def change_password(self, user_id, new_password, current_password=None, *, admin_reset=False):
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise ValueError("User not found.")
            self._validate(row["username"], new_password, row["role"])
            if not admin_reset and (not isinstance(current_password, str) or not hmac.compare_digest(
                    self._password(current_password, row["salt"]), row["password_hash"])):
                raise ValueError("Current password is incorrect.")
            salt = secrets.token_bytes(32)
            connection.execute("UPDATE users SET salt=?,password_hash=? WHERE id=?", (salt, self._password(new_password, salt), user_id))
            connection.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        safe_audit(self.root, "user.password_changed", {"user_id": user_id, "admin_reset": admin_reset})
        return {"changed": True, "sessions_revoked": True}

    def update_user(self, user_id, actor_id, *, role=None, disabled=None):
        if role is not None and role not in ROLES:
            raise ValueError("Role must be admin, analyst or viewer.")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise ValueError("User not found.")
            new_role = role or row["role"]
            new_disabled = bool(row["disabled"]) if disabled is None else disabled
            if user_id == actor_id and new_disabled:
                raise ValueError("You cannot disable your own account.")
            if row["role"] == "admin" and not row["disabled"] and (new_role != "admin" or new_disabled):
                if connection.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[0] <= 1:
                    raise ValueError("Keep at least one enabled administrator.")
            connection.execute("UPDATE users SET role=?,disabled=? WHERE id=?", (new_role, int(new_disabled), user_id))
            connection.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        safe_audit(self.root, "user.updated", {"user_id": user_id, "actor_id": actor_id, "role": new_role, "disabled": new_disabled})
        return next(user for user in self.list_users() if user["id"] == user_id)


def safe_audit(root, event, details=None):
    """Best-effort audit: an already committed operation must keep its success receipt."""
    try:
        audit(root, event, details)
        return True
    except Exception:
        logging.getLogger("eda.audit").exception("audit_append_failed event=%s", event)
        return False
