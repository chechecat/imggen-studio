"""User accounts, sessions, invitations, credits and admin API.

This module is intentionally independent of app.py so it can be tested
without starting the generation workers.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

SESSION_COOKIE = "imggen_session"
_ATTEMPT_LOCK = threading.Lock()
_ATTEMPTS: dict[str, list[float]] = {}


def _rate_allowed(key: str, limit: int = 10, window: int = 60) -> bool:
    now = time.time()
    with _ATTEMPT_LOCK:
        hits = [t for t in _ATTEMPTS.get(key, []) if now - t < window]
        if len(hits) >= limit:
            _ATTEMPTS[key] = hits
            return False
        hits.append(now)
        _ATTEMPTS[key] = hits
        return True


def _clear_rate(key: str) -> None:
    with _ATTEMPT_LOCK:
        _ATTEMPTS.pop(key, None)

# 用户对外 ID：6 位随机英文数字。
# 刻意去掉 0/O/o、1/l/I：这串东西是给人念、给人抄的，形近字符只会制造事故。
UID_LEN = 6
UID_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz"


def new_uid() -> str:
    return "".join(secrets.choice(UID_ALPHABET) for _ in range(UID_LEN))


CREDIT_COST_IMAGE = 1
CREDIT_COST_VIDEO_SECOND = 5
DEFAULT_STORAGE_QUOTA_MB = 2048  # 普通用户默认 2 GB；0 表示不限


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid TEXT,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'pending',
  adult_allowed INTEGER NOT NULL DEFAULT 0,
  credits INTEGER NOT NULL DEFAULT 0,
  storage_quota_mb INTEGER NOT NULL DEFAULT 2048,
  created_at TEXT NOT NULL,
  approved_at TEXT,
  approved_by INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  csrf_token TEXT NOT NULL,
  adult_unlocked INTEGER NOT NULL DEFAULT 0,
  expires_at TEXT NOT NULL,
  ip TEXT NOT NULL DEFAULT '',
  user_agent TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY,
  created_by INTEGER NOT NULL,
  uses_left INTEGER NOT NULL DEFAULT 1,
  expires_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS credit_ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  delta INTEGER NOT NULL,
  balance_after INTEGER NOT NULL,
  reason TEXT NOT NULL,
  job_id TEXT,
  created_at TEXT NOT NULL
);
"""


def job_credit_cost(route: str, count: int, video_seconds: float = 0) -> int:
    """Credits charged for one submitted job."""
    if route == "i2v":
        return max(1, int(round(float(video_seconds) * CREDIT_COST_VIDEO_SECOND)))
    return max(1, int(count) * CREDIT_COST_IMAGE)


def can_access_job(user: dict | None, job: dict | None) -> bool:
    if not user or not job:
        return False
    if user.get("role") == "admin":
        return True
    return job.get("owner_id") == user.get("id")


def material_visible(user: dict | None, item: dict | None) -> bool:
    if not user or not item:
        return False
    if user.get("role") == "admin":
        return True
    if item.get("visibility", "public") == "public":
        return True
    return item.get("owner_id") == user.get("id")


class UserStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def init_db(self) -> None:
        with self.lock, self.connect() as con:
            con.executescript(SCHEMA)
            cols = {row[1] for row in con.execute("PRAGMA table_info(users)").fetchall()}
            # 用户对外 ID 是 6 位随机码；数值主键继续当内部外键用（jobs/素材都指着它）
            if "uid" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN uid TEXT")
            self._fill_missing_uids(con)
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_uid ON users(uid)")
            if "adult_allowed" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN adult_allowed INTEGER NOT NULL DEFAULT 0")
            if "storage_quota_mb" not in cols:
                con.execute(
                    f"ALTER TABLE users ADD COLUMN storage_quota_mb INTEGER NOT NULL DEFAULT {DEFAULT_STORAGE_QUOTA_MB}"
                )
                con.execute("UPDATE users SET storage_quota_mb=0 WHERE role='admin'")
            scols = {row[1] for row in con.execute("PRAGMA table_info(sessions)").fetchall()}
            if "adult_unlocked" not in scols:
                con.execute("ALTER TABLE sessions ADD COLUMN adult_unlocked INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _row(row) -> dict | None:
        return dict(row) if row else None

    @staticmethod
    def _fill_missing_uids(con) -> None:
        """给老数据补随机 ID。幂等：已经有的不重发，重启多少次都一样。"""
        rows = con.execute("SELECT id, uid FROM users").fetchall()
        taken = {r[1] for r in rows if r[1]}
        for row in rows:
            if row[1]:
                continue
            uid = new_uid()
            while uid in taken:
                uid = new_uid()
            taken.add(uid)
            con.execute("UPDATE users SET uid=? WHERE id=?", (uid, row[0]))

    def resolve_id(self, ref) -> int:
        """把对外 ID（6 位随机码）转成内部数值主键。

        兼容纯数字的旧 ID：升级前管理员链接/书签里还是 /users/3/... 这种。
        """
        text = str(ref or "").strip()
        if not text:
            raise LookupError("用户不存在")
        with self.connect() as con:
            row = con.execute("SELECT id FROM users WHERE uid=?", (text,)).fetchone()
            if row:
                return int(row[0])
            if text.isdigit():
                row = con.execute("SELECT id FROM users WHERE id=?", (int(text),)).fetchone()
                if row:
                    return int(row[0])
        raise LookupError("用户不存在")

    def _free_uid(self, con) -> str:
        for _ in range(50):
            uid = new_uid()
            if not con.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
                return uid
        raise RuntimeError("无法生成唯一用户 ID")

    def create_user(self, email, password, display_name, role="user",
                    status="pending", credits=0, adult_allowed=0, storage_quota_mb=None) -> dict:
        email = str(email).strip().lower()
        if "@" not in email:
            raise ValueError("邮箱不合法")
        if len(str(password)) < 8:
            raise ValueError("密码至少 8 位")
        if role not in ("admin", "user") or status not in ("pending", "active", "blocked"):
            raise ValueError("非法角色或状态")
        if storage_quota_mb is None:
            quota_mb = 0 if role == "admin" else DEFAULT_STORAGE_QUOTA_MB
        else:
            quota_mb = max(0, int(storage_quota_mb))
        with self.lock, self.connect() as con:
            uid = self._free_uid(con)
            cur = con.execute(
                "INSERT INTO users (uid, email, password_hash, display_name, role, status, adult_allowed, credits, storage_quota_mb, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, email, generate_password_hash(str(password)),
                 str(display_name).strip() or email, role, status, int(bool(adult_allowed)), int(credits), quota_mb, utcnow()),
            )
            row = con.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_user(self, user_id: int) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def get_user_by_email(self, email: str) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute(
                "SELECT * FROM users WHERE email=?", (str(email).strip().lower(),)).fetchone())

    def authenticate(self, email: str, password: str) -> dict | None:
        user = self.get_user_by_email(email)
        if not user or user["status"] == "blocked":
            return None
        if check_password_hash(user["password_hash"], str(password)):
            return user
        return None

    def list_users(self) -> list[dict]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT id,uid,email,display_name,role,status,adult_allowed,credits,storage_quota_mb,created_at "
                "FROM users ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def set_status(self, user_id: int, status: str) -> None:
        if status not in ("pending", "active", "blocked"):
            raise ValueError("非法状态")
        with self.lock, self.connect() as con:
            con.execute(
                "UPDATE users SET status=?, approved_at=CASE WHEN ?='active' THEN ? ELSE approved_at END "
                "WHERE id=?",
                (status, status, utcnow(), user_id),
            )
            if status == "blocked":
                con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def set_adult_allowed(self, user_id: int, allowed: bool) -> None:
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET adult_allowed=? WHERE id=?",
                        (1 if allowed else 0, user_id))
            if not allowed:
                con.execute("UPDATE sessions SET adult_unlocked=0 WHERE user_id=?", (user_id,))

    def set_storage_quota(self, user_id: int, quota_mb: int) -> int:
        quota_mb = int(quota_mb)
        if quota_mb < 0 or quota_mb > 1048576:
            raise ValueError("配额必须在 0（不限）到 1048576 MB 之间")
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET storage_quota_mb=? WHERE id=?", (quota_mb, user_id))
        return quota_mb

    def set_password(self, user_id: int, password: str) -> None:
        if len(str(password)) < 8:
            raise ValueError("密码至少 8 位")
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET password_hash=? WHERE id=?",
                        (generate_password_hash(str(password)), user_id))

    def _ledger(self, con, user_id, delta, reason, job_id=None) -> int:
        row = con.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        balance = int(row["credits"]) + int(delta)
        if balance < 0:
            raise ValueError("余额不足")
        con.execute("UPDATE users SET credits=? WHERE id=?", (balance, user_id))
        con.execute(
            "INSERT INTO credit_ledger (user_id, delta, balance_after, reason, job_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, int(delta), balance, reason, job_id, utcnow()),
        )
        return balance

    def add_credits(self, user_id, delta, reason, job_id=None) -> int:
        with self.lock, self.connect() as con:
            return self._ledger(con, user_id, delta, reason, job_id)

    def reserve_credits(self, user_id, amount, job_id) -> bool:
        amount = int(amount)
        if amount <= 0:
            return True
        with self.lock, self.connect() as con:
            row = con.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None or int(row["credits"]) < amount:
                return False
            self._ledger(con, user_id, -amount, "job_reserve", job_id)
            return True

    def refund_credits(self, user_id, amount, job_id) -> None:
        if int(amount) > 0:
            with self.lock, self.connect() as con:
                self._ledger(con, user_id, int(amount), "job_refund", job_id)

    def create_session(self, user_id, ip="", user_agent="") -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(timespec="seconds")
        with self.lock, self.connect() as con:
            con.execute(
                "INSERT INTO sessions (user_id, token_hash, csrf_token, expires_at, ip, user_agent, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, token_hash, csrf, expires, ip, user_agent, utcnow()),
            )
        return token, csrf

    def _session_row(self, token: str):
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.connect() as con:
            return con.execute(
                "SELECT s.*, u.id AS owner_pk FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.expires_at>?", (token_hash, utcnow())).fetchone()

    def user_from_session(self, token: str) -> dict | None:
        row = self._session_row(token)
        return self.get_user(row["owner_pk"]) if row else None

    def csrf_from_session(self, token: str) -> str:
        row = self._session_row(token)
        return row["csrf_token"] if row else ""

    def adult_from_session(self, token: str) -> bool:
        row = self._session_row(token)
        return bool(row and row["adult_unlocked"])

    def set_session_adult(self, token: str, unlocked: bool) -> None:
        if not token:
            return
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.lock, self.connect() as con:
            con.execute("UPDATE sessions SET adult_unlocked=? WHERE token_hash=?",
                        (1 if unlocked else 0, token_hash))

    def delete_session(self, token: str) -> None:
        if not token:
            return
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int, keep_token: str = "") -> None:
        with self.lock, self.connect() as con:
            if keep_token:
                keep_hash = hashlib.sha256(keep_token.encode()).hexdigest()
                con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?",
                            (user_id, keep_hash))
            else:
                con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def create_invite(self, created_by, uses_left=1, expires_at=None) -> str:
        code = secrets.token_urlsafe(9)
        with self.lock, self.connect() as con:
            con.execute(
                "INSERT INTO invites (code, created_by, uses_left, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (code, created_by, int(uses_left), expires_at, utcnow()),
            )
        return code

    def consume_invite(self, code: str) -> bool:
        if not code:
            return False
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
            if not row or int(row["uses_left"]) <= 0:
                return False
            if row["expires_at"] and row["expires_at"] < utcnow():
                return False
            con.execute("UPDATE invites SET uses_left=uses_left-1 WHERE code=?", (code,))
            return True

    def list_invites(self) -> list[dict]:
        with self.connect() as con:
            rows = con.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def revoke_invite(self, code: str) -> None:
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM invites WHERE code=?", (code,))


def _cookie_user(store: UserStore) -> dict | None:
    return store.user_from_session(request.cookies.get(SESSION_COOKIE, ""))


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        store: UserStore = current_app.extensions["user_store"]
        user = _cookie_user(store)
        if not user:
            return jsonify({"error": "未登录"}), 401
        g.user = user
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if g.user["role"] != "admin":
            return jsonify({"error": "需要管理员权限"}), 403
        return fn(*args, **kwargs)
    return wrapper


def csrf_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        store: UserStore = current_app.extensions["user_store"]
        token = request.cookies.get(SESSION_COOKIE, "")
        if request.headers.get("X-CSRF-Token") != store.csrf_from_session(token):
            return jsonify({"error": "CSRF 校验失败"}), 403
        return fn(*args, **kwargs)
    return wrapper


def _public_user(user: dict) -> dict:
    """对外只给 6 位随机 ID：顺序主键会暴露注册先后和用户总数。"""
    out = {
        k: user[k]
        for k in ("email", "display_name", "role", "status", "adult_allowed", "credits", "storage_quota_mb")
        if k in user
    }
    public_id = user.get("uid") or user.get("id")
    out["id"] = public_id
    out["uid"] = public_id
    return out


def create_auth_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("auth", __name__, url_prefix="/api/auth")

    @bp.post("/register")
    def register():
        ip = request.remote_addr or "unknown"
        if not _rate_allowed("register:" + ip, limit=5):
            return jsonify({"error": "注册过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        email = str(data.get("email") or "").strip().lower()
        password = str(data.get("password") or "")
        name = str(data.get("display_name") or "").strip()
        if "@" not in email or len(password) < 8:
            return jsonify({"error": "邮箱或密码不合法"}), 400
        if store.get_user_by_email(email):
            return jsonify({"error": "注册失败"}), 409
        invited = store.consume_invite(str(data.get("invite_code") or ""))
        try:
            user = store.create_user(email, password, name,
                                     status="active" if invited else "pending")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"user": _public_user(user)}), 201

    @bp.post("/login")
    def login():
        ip = request.remote_addr or "unknown"
        if not _rate_allowed("login:" + ip):
            return jsonify({"error": "尝试过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        user = store.authenticate(str(data.get("email") or ""), str(data.get("password") or ""))
        if not user:
            return jsonify({"error": "邮箱或密码错误"}), 401
        _clear_rate("login:" + ip)
        token, csrf = store.create_session(user["id"], request.remote_addr or "",
                                           request.user_agent.string)
        resp = jsonify({"user": _public_user(user), "csrf": csrf, "adult_unlocked": False})
        secure = request.is_secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax",
                        secure=secure, max_age=30 * 86400)
        return resp

    @bp.post("/logout")
    def logout():
        store.delete_session(request.cookies.get(SESSION_COOKIE, ""))
        resp = jsonify({"ok": True})
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @bp.get("/me")
    def me():
        user = _cookie_user(store)
        if not user:
            return jsonify({"error": "未登录"}), 401
        token = request.cookies.get(SESSION_COOKIE, "")
        csrf = store.csrf_from_session(token)
        return jsonify({"user": _public_user(user), "csrf": csrf,
                        "adult_unlocked": store.adult_from_session(token)})

    @bp.post("/change-password")
    @login_required
    @csrf_required
    def change_password():
        ip = request.remote_addr or "unknown"
        rate_key = f"chpwd:{g.user['id']}:{ip}"
        if not _rate_allowed(rate_key, limit=10):
            return jsonify({"error": "尝试过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        old_password = str(data.get("old_password") or "")
        new_password = str(data.get("new_password") or "")
        if not old_password or not check_password_hash(g.user["password_hash"], old_password):
            return jsonify({"error": "当前密码错误"}), 400
        if len(new_password) < 8:
            return jsonify({"error": "新密码至少 8 位"}), 400
        if new_password == old_password:
            return jsonify({"error": "新密码不能与当前密码相同"}), 400
        _clear_rate(rate_key)
        store.set_password(g.user["id"], new_password)
        token = request.cookies.get(SESSION_COOKIE, "")
        store.delete_user_sessions(g.user["id"], keep_token=token)
        return jsonify({"ok": True})

    return bp


def create_admin_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("admin", __name__, url_prefix="/api/admin")

    @bp.errorhandler(404)
    def _not_found(err):
        # 这是 API：404 也要给 JSON，否则前端 e.message 拿到整页 HTML
        return jsonify({"error": getattr(err, "description", None) or "未找到"}), 404

    @bp.get("/users")
    @admin_required
    def users():
        items = store.list_users()
        usage_fn = current_app.extensions.get("storage_usage_fn")
        out = []
        for u in items:
            used = 0
            if callable(usage_fn):
                try:
                    used = int(usage_fn(u["id"]))   # 内部数值主键，不对外
                except Exception:  # noqa: BLE001
                    used = 0
            row = {k: v for k, v in u.items() if k != "id"}
            row["id"] = u.get("uid") or u["id"]
            row["storage_used_bytes"] = used
            out.append(row)
        return jsonify({"users": out})

    def _internal_id(ref):
        """路由参数是 6 位随机 ID（兼容旧数字 ID）。"""
        try:
            return store.resolve_id(ref)
        except LookupError:
            abort(404, description="用户不存在")

    @bp.post("/users/<user_id>/approve")
    @admin_required
    @csrf_required
    def approve(user_id):
        store.set_status(_internal_id(user_id), "active")
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/block")
    @admin_required
    @csrf_required
    def block(user_id):
        store.set_status(_internal_id(user_id), "blocked")
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/unblock")
    @admin_required
    @csrf_required
    def unblock(user_id):
        store.set_status(_internal_id(user_id), "active")
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/credits")
    @admin_required
    @csrf_required
    def credits(user_id):
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        try:
            delta = int(data.get("delta"))
        except (TypeError, ValueError):
            return jsonify({"error": "积分必须是整数"}), 400
        if delta == 0:
            return jsonify({"error": "积分不能为 0"}), 400
        try:
            balance = store.add_credits(internal_id, delta, "admin")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "credits": balance})

    @bp.post("/users/<user_id>/adult")
    @admin_required
    @csrf_required
    def adult(user_id):
        data = request.get_json(silent=True) or {}
        store.set_adult_allowed(_internal_id(user_id), bool(data.get("allowed")))
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/storage-quota")
    @admin_required
    @csrf_required
    def storage_quota(user_id):
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        try:
            quota_mb = store.set_storage_quota(internal_id, int(data.get("quota_mb")))
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "storage_quota_mb": quota_mb})

    @bp.post("/users/<user_id>/reset-password")
    @admin_required
    @csrf_required
    def reset_password(user_id):
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        password = str(data.get("password") or "")
        if len(password) < 8:
            return jsonify({"error": "密码至少 8 位"}), 400
        store.set_password(internal_id, password)
        store.delete_user_sessions(internal_id)
        return jsonify({"ok": True})

    @bp.get("/invites")
    @admin_required
    def list_invites():
        return jsonify({"invites": store.list_invites()})

    @bp.post("/invites")
    @admin_required
    @csrf_required
    def create_invite():
        data = request.get_json(silent=True) or {}
        try:
            uses = max(1, min(100, int(data.get("uses_left") or 1)))
        except (TypeError, ValueError):
            uses = 1
        code = store.create_invite(g.user["id"], uses)
        return jsonify({"code": code, "uses_left": uses}), 201

    @bp.post("/invites/<code>/revoke")
    @admin_required
    @csrf_required
    def revoke_invite(code):
        store.revoke_invite(code)
        return jsonify({"ok": True})

    return bp
