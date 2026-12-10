"""User accounts, sessions, invitations, credits and admin API.

This module is intentionally independent of app.py so it can be tested
without starting the generation workers.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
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
        # 被持续扫时键会无限增长（每个 IP 一个键）；超过阈值就清一遍旧键
        if len(_ATTEMPTS) > 5000:
            stale = [k for k, hits in _ATTEMPTS.items()
                     if not hits or now - hits[-1] > 3600]
            for k in stale:
                _ATTEMPTS.pop(k, None)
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


def client_ip() -> str:
    """真实访客 IP（限流必须用它，否则限流形同虚设）。

    站点在 Cloudflare 后面：nginx 直收连接时的 $remote_addr 是边缘节点地址。
    直接拿它当限流键会造成两个后果：
      1. 同一地区的所有用户共用一个桶，一个人狂刷就能把整片区域挤到 429；
      2. 攻击者换线路会落到不同边缘节点，各拿一个新桶，分布式撞库反而绕得过。

    nginx 已用 real_ip 把 $remote_addr 还原成访客地址，并回填到
    CF-Connecting-IP，所以这里优先取它。
    这两个头可以信任 —— gunicorn 只绑 127.0.0.1:18700，只有本机 nginx 能连进来，
    外部无法直接伪造；连直连源站 IP 的请求也会被 real_ip 丢弃伪造值。
    """
    for header in ("CF-Connecting-IP", "X-Real-IP"):
        value = (request.headers.get(header) or "").strip()
        if value:
            return value
    return request.remote_addr or "unknown"

# ---------- 密码强度 ----------
# 规则有意偏向「足够长 + 不在常见密码表 + 与身份无关」，而不是强制大小写符号混用：
# NIST SP 800-63B 明确指出强制复杂度收益低、副作用大（用户会把 a 换成 @、把 o 换成 0，
# 依然可预测），长度和是否在泄露库里才是真正决定强度的东西。
PASSWORD_MIN_LEN = 10
PASSWORD_MAX_LEN = 128
WEAK_PASSWORDS = frozenset({
    "12345678", "123456789", "1234567890", "12341234", "123123123", "11111111",
    "00000000", "88888888", "66666666", "password", "password1", "password12",
    "password123", "password1234", "passw0rd", "p@ssw0rd", "passw0rd1",
    "qwerty", "qwerty123", "qwertyuiop", "qwerty12345", "asdfghjkl", "zxcvbnm",
    "abc123", "abc123456", "abcd1234", "a123456", "a1234567", "a123456789",
    "aa123456", "aa123456789", "1qaz2wsx", "1qazxsw2", "1q2w3e4r", "qazwsx123",
    "iloveyou", "iloveyou1", "woaini", "woaini1314", "woaini520", "5201314",
    "1314520", "5201314520", "qq123456", "qq123456789", "admin123", "admin1234",
    "admin888", "administrator", "admin12345", "admin123456", "root1234", "test1234", "guest1234", "letmein",
    "letmein1", "welcome", "welcome1", "welcome123", "monkey123", "dragon123",
    "football", "baseball", "sunshine", "princess", "shadow123", "master123",
    "superman", "batman123", "trustno1", "starwars", "whatever", "changeme",
    "changeme123", "default123", "temp1234", "temp123456", "testtest", "mypassword",
})


def password_problem(password, email: str = "", display_name: str = "") -> str:
    """返回拒绝理由；空串表示通过。

    只在设置/修改密码时校验 —— 不回头检查老密码，
    否则现有用户会被立刻锁在门外。
    """
    pwd = str(password or "")
    if len(pwd) < PASSWORD_MIN_LEN:
        return f"密码至少 {PASSWORD_MIN_LEN} 位"
    if len(pwd) > PASSWORD_MAX_LEN:
        return f"密码最多 {PASSWORD_MAX_LEN} 位"
    lower = pwd.lower()
    if lower in WEAK_PASSWORDS:
        return "这个密码太常见，很容易被猜中，请换一个"
    if pwd.isdigit():
        return "密码不能全是数字"
    if len(set(pwd)) <= 2:
        return "密码重复字符太多，请换一个"
    # 与邮箱/昵称过于相似：只比本地部分（@ 前），且 ≥4 位，
    # 避开 1~2 位短用户名导致的误伤。
    for text in (str(email or ""), str(display_name or "")):
        local = text.strip().lower().split("@", 1)[0]
        if len(local) >= 4 and local in lower:
            return "密码不能包含你的邮箱或昵称"
    return ""


# 用户对外 ID：6 位随机英文数字。
# 刻意去掉 0/O/o、1/l/I：这串东西是给人念、给人抄的，形近字符只会制造事故。
UID_LEN = 6
UID_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz"


def new_uid() -> str:
    return "".join(secrets.choice(UID_ALPHABET) for _ in range(UID_LEN))


CREDIT_COST_IMAGE = 1
CREDIT_COST_VIDEO_SECOND = 5
DEFAULT_STORAGE_QUOTA_MB = 2048  # 普通用户默认 2 GB；0 表示不限

# 登录锁定：前 4 次失败只计数，第 5 次起递增锁定。
# 按「邮箱」和「IP」各算一份 —— 只锁 IP 拦不住分布式撞库，只锁账号又能被
# 拿去故意锁死别人，两个维度一起才兼顾。
THROTTLE_FREE_FAILS = 4
THROTTLE_BASE_LOCK = 60          # 秒
THROTTLE_MAX_LOCK = 900          # 15 分钟封顶
THROTTLE_DECAY = 6 * 3600        # 最后一次失败后 6 小时无动作，计数归零

# 单用户最多保留几个有效会话（超出踢最旧的）。
# 取 10：一个人常有手机+平板+公司电脑+家里电脑，再留几个备用；超过 10 基本是
# 反复登录或用工具刷，没有保留价值，反而是 cookie 泄露后的风险面。
MAX_SESSIONS_PER_USER = 10

# 无审查内容的确认版本。
# 这是「自我声明 + 服务端留痕」，不是年龄核实：真正核实年龄需要证件核验，
# 必须由第三方 KYC 服务完成，本项目没有也不应该自行收集身份证件。
# 它的作用是：用户必须明确确认过，且这个确认有时间戳 / IP / 条款版本可审计；
# 条款改动时把版本号加 1，所有人会被要求重新确认。
ADULT_ACK_VERSION = 1
ADULT_ACK_TEXT = (
    "我已年满 18 岁，并了解本站包含无审查内容；"
    "我自愿查看这些内容，且所在地区法律不禁止我查看。"
)

# 审计日志保留条数。只增不减的表最终会拖慢每一次写入，必须有上限。
AUDIT_KEEP = 20000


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
  adult_ack_at TEXT,
  adult_ack_ip TEXT,
  adult_ack_version INTEGER NOT NULL DEFAULT 0,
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
CREATE TABLE IF NOT EXISTS auth_throttle (
  key TEXT PRIMARY KEY,
  fails INTEGER NOT NULL DEFAULT 0,
  locked_until REAL NOT NULL DEFAULT 0,
  last_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor_id INTEGER,
  actor_email TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);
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
            if "adult_ack_at" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN adult_ack_at TEXT")
                con.execute("ALTER TABLE users ADD COLUMN adult_ack_ip TEXT")
                con.execute("ALTER TABLE users ADD COLUMN adult_ack_version INTEGER NOT NULL DEFAULT 0")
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
        problem = password_problem(password, email, display_name)
        if problem:
            raise ValueError(problem)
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
                # 关掉授权就清确认记录：下次开通必须重新确认，
                # 不能拿半年前那次声明当成现在的同意。
                con.execute(
                    "UPDATE users SET adult_ack_at=NULL, adult_ack_ip=NULL, adult_ack_version=0 "
                    "WHERE id=?", (user_id,))

    def set_storage_quota(self, user_id: int, quota_mb: int) -> int:
        quota_mb = int(quota_mb)
        if quota_mb < 0 or quota_mb > 1048576:
            raise ValueError("配额必须在 0（不限）到 1048576 MB 之间")
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET storage_quota_mb=? WHERE id=?", (quota_mb, user_id))
        return quota_mb

    def set_password(self, user_id: int, password: str) -> None:
        user = self.get_user(user_id) or {}
        problem = password_problem(password, user.get("email", ""), user.get("display_name", ""))
        if problem:
            raise ValueError(problem)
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
            # 先清过期记录：sessions 只增不减会无限长大。
            con.execute("DELETE FROM sessions WHERE expires_at<=?", (utcnow(),))
            con.execute(
                "INSERT INTO sessions (user_id, token_hash, csrf_token, expires_at, ip, user_agent, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, token_hash, csrf, expires, ip, user_agent, utcnow()),
            )
            # 单用户会话上限：超出就踢最旧的。
            # 不设上限的后果：cookie 泄了之后旧会话永远有效（实测管理员积到 52 个）。
            stale = con.execute(
                "SELECT id FROM sessions WHERE user_id=? ORDER BY created_at DESC, id DESC "
                "LIMIT -1 OFFSET ?", (user_id, MAX_SESSIONS_PER_USER)).fetchall()
            if stale:
                con.executemany("DELETE FROM sessions WHERE id=?", [(r[0],) for r in stale])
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

    # ---------- 登录锁定（按账号 / 按 IP 两维）----------
    def throttle_remaining(self, key: str) -> int:
        """还剩多少秒处于锁定；0 表示可以继续尝试。"""
        now = time.time()
        with self.connect() as con:
            row = con.execute(
                "SELECT locked_until, last_at FROM auth_throttle WHERE key=?", (key,)).fetchone()
        if not row:
            return 0
        # 很久没动过就当作自然过期，不让人永远卡在锁定里
        # （last_at 为 0 也算“很久”，不能因为它是 falsy 就跳过）
        if now - float(row["last_at"] or 0) > THROTTLE_DECAY:
            return 0
        return max(0, int(round(float(row["locked_until"]) - now)))

    def throttle_fail(self, key: str) -> int:
        """记一次失败，返回本次触发的锁定时长（秒）。0 = 还在免费额度内。"""
        now = time.time()
        with self.lock, self.connect() as con:
            row = con.execute(
                "SELECT fails, last_at FROM auth_throttle WHERE key=?", (key,)).fetchone()
            fails = int(row["fails"]) if row else 0
            if row and now - float(row["last_at"] or 0) > THROTTLE_DECAY:
                fails = 0
            fails += 1
            lock = 0
            if fails > THROTTLE_FREE_FAILS:
                steps = fails - THROTTLE_FREE_FAILS - 1
                lock = min(THROTTLE_MAX_LOCK, THROTTLE_BASE_LOCK * (2 ** min(steps, 8)))
            con.execute(
                "INSERT INTO auth_throttle (key, fails, locked_until, last_at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET fails=excluded.fails, "
                "locked_until=excluded.locked_until, last_at=excluded.last_at",
                (key, fails, now + lock, now),
            )
        return lock

    def throttle_clear(self, key: str) -> None:
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM auth_throttle WHERE key=?", (key,))

    # ---------- 登录设备（会话）管理 ----------
    def session_id_for_token(self, token: str) -> int | None:
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.connect() as con:
            row = con.execute("SELECT id FROM sessions WHERE token_hash=?", (token_hash,)).fetchone()
        return int(row[0]) if row else None

    def list_sessions(self, user_id: int) -> list[dict]:
        """只列未过期的；token_hash 绝不下发。"""
        with self.connect() as con:
            rows = con.execute(
                "SELECT id, ip, user_agent, created_at, expires_at FROM sessions "
                "WHERE user_id=? AND expires_at>? ORDER BY created_at DESC",
                (user_id, utcnow())).fetchall()
        return [dict(r) for r in rows]

    def revoke_session(self, user_id: int, session_id: int) -> bool:
        """WHERE 里同时卡 user_id：不能靠改 session id 踢别人下线。"""
        with self.lock, self.connect() as con:
            cur = con.execute("DELETE FROM sessions WHERE id=? AND user_id=?",
                              (int(session_id), user_id))
            return cur.rowcount > 0

    def revoke_other_sessions(self, user_id: int, keep_token: str) -> int:
        with self.lock, self.connect() as con:
            if keep_token:
                keep_hash = hashlib.sha256(keep_token.encode()).hexdigest()
                cur = con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?",
                                  (user_id, keep_hash))
            else:
                cur = con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            return cur.rowcount

    def revoke_all_sessions(self, user_id: int) -> int:
        """管理员强制下线：删掉该用户全部会话，包括他当前的。"""
        with self.lock, self.connect() as con:
            cur = con.execute("DELETE FROM sessions WHERE user_id=?", (int(user_id),))
            return cur.rowcount

    # ---------- 无审查内容确认（自我声明 + 留痕）----------
    def adult_ack_info(self, user_id: int) -> dict:
        """当前确认状态。needs_ack=True 时前端必须弹确认框。"""
        with self.connect() as con:
            row = con.execute(
                "SELECT adult_ack_at, adult_ack_ip, adult_ack_version FROM users WHERE id=?",
                (int(user_id),)).fetchone()
        if not row:
            return {"ack_at": None, "ack_ip": None, "ack_version": 0,
                    "current_version": ADULT_ACK_VERSION, "needs_ack": True}
        version = int(row["adult_ack_version"] or 0)
        return {
            "ack_at": row["adult_ack_at"],
            "ack_ip": row["adult_ack_ip"],
            "ack_version": version,
            "current_version": ADULT_ACK_VERSION,
            "needs_ack": version < ADULT_ACK_VERSION,
        }

    def record_adult_ack(self, user_id: int, ip: str = "") -> dict:
        """写入确认时间/IP/版本。重复确认会覆盖成最新一次（保留最后一次意图）。"""
        with self.lock, self.connect() as con:
            con.execute(
                "UPDATE users SET adult_ack_at=?, adult_ack_ip=?, adult_ack_version=? WHERE id=?",
                (utcnow(), str(ip or "")[:64], ADULT_ACK_VERSION, int(user_id)))
        return self.adult_ack_info(user_id)

    def clear_adult_ack(self, user_id: int) -> None:
        """管理员关闭授权时一并清掉确认记录：下次开通要重新确认。"""
        with self.lock, self.connect() as con:
            con.execute(
                "UPDATE users SET adult_ack_at=NULL, adult_ack_ip=NULL, adult_ack_version=0 "
                "WHERE id=?", (int(user_id),))

    # ---------- 操作审计 ----------
    def audit(self, actor, action: str, target: str = "", detail: str = "",
              ip: str = "") -> None:
        """写一条审计记录。

        用 try 包住：审计写入失败不能连带业务失败（比如磁盘满），
        但也不能静默——会往 stderr 打一行，便于发现。
        自动保留最近 AUDIT_KEEP 条。
        """
        actor = actor or {}
        try:
            with self.lock, self.connect() as con:
                con.execute(
                    "INSERT INTO audit_log (at, actor_id, actor_email, action, target, detail, ip) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (utcnow(), actor.get("id"), str(actor.get("email") or "")[:120],
                     str(action)[:64], str(target)[:120], str(detail)[:400],
                     str(ip or "")[:64]))
                n = con.execute("SELECT count(*) FROM audit_log").fetchone()[0]
                if n > AUDIT_KEEP:
                    con.execute(
                        "DELETE FROM audit_log WHERE id <= (SELECT id FROM audit_log "
                        "ORDER BY id DESC LIMIT 1 OFFSET ?)", (AUDIT_KEEP,))
        except Exception as exc:  # noqa: BLE001
            try:
                print("[audit] 写入失败: %r" % (exc,), file=sys.stderr)
            except Exception:  # noqa: BLE001
                pass

    def list_audit(self, limit: int = 200, action: str = "") -> list[dict]:
        limit = max(1, min(int(limit), 1000))
        with self.connect() as con:
            if action:
                rows = con.execute(
                    "SELECT * FROM audit_log WHERE action=? ORDER BY id DESC LIMIT ?",
                    (action, limit)).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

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


# ---------- Cloudflare Turnstile（人机验证）----------
# 只拦注册：登录已经有限流 + 账号锁定，再叠一层容易误伤正常用户。
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_TIMEOUT = 8


def turnstile_keys() -> tuple[str, str]:
    return (os.environ.get("TURNSTILE_SITE_KEY", "").strip(),
            os.environ.get("TURNSTILE_SECRET_KEY", "").strip())


def turnstile_enabled() -> bool:
    site_key, secret = turnstile_keys()
    return bool(site_key and secret)


def turnstile_verify(token: str, ip: str = "") -> bool:
    """通过返回 True。

    没配密钥时直接放行（功能处于休眠状态，不影响现网）。
    配了密钥就必须过；验证服务连不上则一律失败—— 宁可暂时不让人注册，
    也不能在“可能正被刷”的时候静默放行。
    """
    _, secret = turnstile_keys()
    if not secret:
        return True
    if not token:
        return False
    body = urllib.parse.urlencode({"secret": secret, "response": token,
                                   "remoteip": ip}).encode()
    try:
        req = urllib.request.Request(TURNSTILE_VERIFY_URL, data=body)
        with urllib.request.urlopen(req, timeout=TURNSTILE_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        return False
    return bool(payload.get("success"))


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

    @bp.get("/public-config")
    def public_config():
        """前端需要的东西（无敏感信息）。Turnstile 未配时返回空串，页面就不渲染控件。"""
        site_key, secret = turnstile_keys()
        return jsonify({"turnstile_site_key": site_key if secret else ""})

    @bp.post("/register")
    def register():
        ip = client_ip()
        if not _rate_allowed("register:" + ip, limit=5):
            return jsonify({"error": "注册过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        if turnstile_enabled() and not turnstile_verify(str(data.get("turnstile_token") or ""), ip):
            return jsonify({"error": "人机验证未通过，请重试"}), 400
        email = str(data.get("email") or "").strip().lower()
        password = str(data.get("password") or "")
        name = str(data.get("display_name") or "").strip()
        if "@" not in email:
            return jsonify({"error": "邮箱格式不正确"}), 400
        problem = password_problem(password, email, name)
        if problem:
            return jsonify({"error": problem}), 400
        if store.get_user_by_email(email):
            return jsonify({"error": "注册失败"}), 409
        invited = store.consume_invite(str(data.get("invite_code") or ""))
        try:
            user = store.create_user(email, password, name,
                                     status="active" if invited else "pending")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        store.audit(user, "auth.register", str(user.get("uid") or ""),
                    "status=%s" % user.get("status"), ip)
        return jsonify({"user": _public_user(user)}), 201

    @bp.post("/login")
    def login():
        ip = client_ip()
        if not _rate_allowed("login:" + ip):
            return jsonify({"error": "尝试过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        email = str(data.get("email") or "").strip().lower()
        password = str(data.get("password") or "")

        # 账号维度锁定：攻击者换 IP 就换不到新桶，之前只按 IP 限流是拦不住的。
        # 只锁邮箱不锁 IP，是为了避免共享出口（公司/学校/手机运营商 NAT）被连坐。
        email_key = "login:email:" + email
        wait = store.throttle_remaining(email_key) if email else 0
        if wait:
            return jsonify({"error": f"失败次数过多，请 {max(1, wait // 60)} 分钟后再试"}), 429

        user = store.authenticate(email, password)
        if not user:
            lock = store.throttle_fail(email_key) if email else 0
            # 登录失败也进审计：暴力破解 / 撞库在这里现形
            store.audit({"id": None, "email": email}, "auth.login_fail", email,
                        "locked=%ds" % lock if lock else "", ip)
            if lock:
                return jsonify({"error": f"失败次数过多，请 {max(1, lock // 60)} 分钟后再试"}), 429
            return jsonify({"error": "邮箱或密码错误"}), 401
        if email:
            store.throttle_clear(email_key)
        _clear_rate("login:" + ip)
        token, csrf = store.create_session(user["id"], ip, request.user_agent.string)
        store.audit(user, "auth.login", str(user.get("uid") or ""),
                    (request.user_agent.string or "")[:120], ip)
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
                        "adult_unlocked": store.adult_from_session(token),
                        "adult_ack": store.adult_ack_info(user["id"])})

    @bp.post("/change-password")
    @login_required
    @csrf_required
    def change_password():
        ip = client_ip()
        rate_key = f"chpwd:{g.user['id']}:{ip}"
        if not _rate_allowed(rate_key, limit=10):
            return jsonify({"error": "尝试过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        old_password = str(data.get("old_password") or "")
        new_password = str(data.get("new_password") or "")
        if not old_password or not check_password_hash(g.user["password_hash"], old_password):
            return jsonify({"error": "当前密码错误"}), 400
        if new_password == old_password:
            return jsonify({"error": "新密码不能与当前密码相同"}), 400
        problem = password_problem(new_password, g.user.get("email", ""),
                                   g.user.get("display_name", ""))
        if problem:
            return jsonify({"error": problem}), 400
        _clear_rate(rate_key)
        store.set_password(g.user["id"], new_password)
        token = request.cookies.get(SESSION_COOKIE, "")
        store.delete_user_sessions(g.user["id"], keep_token=token)
        store.audit(g.user, "auth.change_password", str(g.user.get("uid") or ""), "", ip)
        return jsonify({"ok": True})

    @bp.get("/sessions")
    @login_required
    def sessions():
        """当前账号的登录设备。不给 token_hash，只给可操作的 session id。"""
        token = request.cookies.get(SESSION_COOKIE, "")
        current = store.session_id_for_token(token)
        rows = store.list_sessions(g.user["id"])
        for row in rows:
            row["current"] = row["id"] == current
        return jsonify({"sessions": rows})

    @bp.post("/sessions/revoke")
    @login_required
    @csrf_required
    def revoke_session():
        data = request.get_json(silent=True) or {}
        try:
            session_id = int(data.get("id"))
        except (TypeError, ValueError):
            return jsonify({"error": "缺少会话 ID"}), 400
        removed = store.revoke_session(g.user["id"], session_id)
        return jsonify({"ok": True, "removed": removed})

    @bp.post("/sessions/revoke-others")
    @login_required
    @csrf_required
    def revoke_others():
        token = request.cookies.get(SESSION_COOKIE, "")
        removed = store.revoke_other_sessions(g.user["id"], token)
        return jsonify({"ok": True, "removed": removed})

    return bp


def create_admin_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("admin", __name__, url_prefix="/api/admin")

    def _audit(action: str, internal_id=None, detail: str = "") -> None:
        """审计一条。目标写邮箱而不写内部数字 ID：日志要给人看。"""
        target = ""
        if internal_id is not None:
            row = store.get_user(int(internal_id)) or {}
            target = row.get("uid") or str(internal_id)
            if row.get("email"):
                target = "%s (%s)" % (target, row["email"])
        store.audit(g.user, action, target, detail, client_ip())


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
        internal_id = _internal_id(user_id)
        store.set_status(internal_id, "active")
        _audit("user.approve", internal_id)
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/block")
    @admin_required
    @csrf_required
    def block(user_id):
        internal_id = _internal_id(user_id)
        store.set_status(internal_id, "blocked")
        _audit("user.block", internal_id)
        return jsonify({"ok": True})

    @bp.post("/users/<user_id>/unblock")
    @admin_required
    @csrf_required
    def unblock(user_id):
        internal_id = _internal_id(user_id)
        store.set_status(internal_id, "active")
        _audit("user.unblock", internal_id)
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
        _audit("user.credits", internal_id, "%+d -> %d" % (delta, balance))
        return jsonify({"ok": True, "credits": balance})

    @bp.post("/users/<user_id>/adult")
    @admin_required
    @csrf_required
    def adult(user_id):
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        allowed = bool(data.get("allowed"))
        store.set_adult_allowed(internal_id, allowed)
        _audit("user.adult", internal_id, "allowed=%s" % allowed)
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
        _audit("user.quota", internal_id, "quota_mb=%d" % quota_mb)
        return jsonify({"ok": True, "storage_quota_mb": quota_mb})

    @bp.post("/users/<user_id>/reset-password")
    @admin_required
    @csrf_required
    def reset_password(user_id):
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        password = str(data.get("password") or "")
        target = store.get_user(internal_id) or {}
        problem = password_problem(password, target.get("email", ""), target.get("display_name", ""))
        if problem:
            return jsonify({"error": problem}), 400
        store.set_password(internal_id, password)
        store.delete_user_sessions(internal_id)
        _audit("user.reset_password", internal_id)
        return jsonify({"ok": True})

    @bp.get("/audit")
    @admin_required
    def audit_log():
        """最近的审计记录。这是“谁干了什么”的唯一可查来源。"""
        try:
            limit = int(request.args.get("limit") or 200)
        except (TypeError, ValueError):
            limit = 200
        rows = store.list_audit(limit, str(request.args.get("action") or ""))
        return jsonify({"logs": rows, "keep": AUDIT_KEEP})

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
        _audit("invite.create", "", "uses=%d" % uses)
        return jsonify({"code": code, "uses_left": uses}), 201

    @bp.get("/users/<user_id>/sessions")
    @admin_required
    def user_sessions(user_id):
        """管理员看某人的登录设备（不包含 token_hash）。"""
        internal_id = _internal_id(user_id)
        token = request.cookies.get(SESSION_COOKIE, "")
        current = store.session_id_for_token(token)
        rows = store.list_sessions(internal_id)
        for row in rows:
            row["current"] = row["id"] == current
        return jsonify({"sessions": rows})

    @bp.post("/users/<user_id>/force-logout")
    @admin_required
    @csrf_required
    def force_logout(user_id):
        """强制下线：踢掉该用户全部会话，不封禁账号。

        用于“密码可能泄露、但还没确认违规”——封禁会连带禁止登录，
        而这里只想让旧会话立刻失效、让他重新登录。
        """
        internal_id = _internal_id(user_id)
        removed = store.revoke_all_sessions(internal_id)
        _audit("user.force_logout", internal_id, "removed=%d" % removed)
        return jsonify({"ok": True, "removed": removed})

    @bp.post("/invites/<code>/revoke")
    @admin_required
    @csrf_required
    def revoke_invite(code):
        store.revoke_invite(code)
        _audit("invite.revoke", "", str(code)[:40])
        return jsonify({"ok": True})

    return bp
