"""User accounts, sessions, invitations, credits and admin API.

This module is intentionally independent of app.py so it can be tested
without starting the generation workers.
"""
from __future__ import annotations

import math
import hashlib
import json
import os
import re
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

from flask import Blueprint, abort, current_app, g, jsonify, redirect, request
from werkzeug.security import check_password_hash, generate_password_hash
import account_mail

SESSION_COOKIE = "imggen_session"
OAUTH_STATE_COOKIE = "imggen_oauth_state"
_ATTEMPT_LOCK = threading.Lock()
_ATTEMPTS: dict[str, list[float]] = {}

# 只用社交登录的账号没有密码。users.password_hash 是 NOT NULL，
# 重建表风险大于收益，所以写一个哨兵值：任何密码都匹配不上，
# 并且能一眼看出“这号没设密码”。
OAUTH_NO_PASSWORD = "!oauth-only"
EMAIL_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
RECOVERY_NOTICE = "如果该邮箱可用于找回密码，我们会发送一封邮件。"
INVALID_EMAIL_LINK = "邮件链接无效、已使用或已过期，请重新申请。"


class InviteEmailVerificationRequired(Exception):
    """The account must verify its email before receiving this invite's credits."""


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def has_usable_password(hash_value) -> bool:
    """这个账号能不能用密码登录。

    werkzeug 的 hash 都以 pbkdf2:/scrypt: 开头；哨兵值不是合法 hash，
    直接丢给 check_password_hash 会抛异常而不是返回 False，所以必须先挡。
    """
    text = str(hash_value or "")
    return bool(text) and not text.startswith("!")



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
PASSWORD_MIN_LEN = 8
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


# 常见弱片段：单独出现很少、但拼起来就是字典前几名。
# 8 位门槛下 abc12345 / qwer1234 / admin888 这类刚好能过，
# 只靠“整串命中常见密码表”挡不住无穷变体，改成“片段可拆解”检测。
_WEAK_TOKENS = frozenset({
    "abc", "abcd", "abcde", "admin", "root", "test", "guest", "user",
    "pass", "passwd", "password", "pwd", "login", "welcome", "qwerty",
    "qwer", "asdf", "zxcv", "ilove", "love", "loveyou", "woaini",
    "520", "1314", "521", "888", "666", "999", "000",
    "1qaz", "2wsx", "1q2w", "3e4r", "qaz", "wsx", "edc", "zaq",
})

_KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_ALNUM_SEQ = (
    "0123456789", "9876543210",
    "abcdefghijklmnopqrstuvwxyz", "zyxwvutsrqponmlkjihgfedcba",
)


def _is_sequential(lower: str, min_run: int = 4) -> bool:
    """整串是否由“连续字符”拼成（qwer1234 / 1234abcd / asdfghjk）。

    判据保守：只认整串都能被连续片段接起来的情况，
    避免把 abcd2024xyz 这类正常密码误伤。min_run=4 是经验值。
    """
    text = str(lower or "")
    if len(text) < min_run:
        return False
    sources = list(_ALNUM_SEQ) + [row + row[::-1] for row in _KEYBOARD_ROWS]
    i = 0
    while i < len(text):
        matched = 0
        for src in sources:
            for direction in (src, src[::-1]):
                run = 0
                while (run < min_run and i + run < len(text)
                       and text[i + run] in direction):
                    pos = direction.find(text[i + run])
                    if pos < 0:
                        break
                    if run > 0:
                        prev_pos = direction.find(text[i + run - 1])
                        if prev_pos < 0 or pos != prev_pos + 1:
                            break
                    run += 1
                matched = max(matched, run)
        if matched < min_run:
            return False
        i += matched
    return True


def _is_all_weak_tokens(lower: str, max_len: int = 12) -> bool:
    """整串能否被拆成若干个“常见弱片段”（abc12345 / admin888 / qwe123）。

    只对短密码（<=12）判定：长密码里出现 "abc" 很自然，
    一刀切会大量误伤。拆解必须覆盖整串，且每一块都够弱。
    """
    text = str(lower or "")
    if len(text) < 4 or len(text) > max_len:
        return False
    n = len(text)
    # reach[i] = 前缀 text[:i] 能否被完整拆解
    reach = [False] * (n + 1)
    reach[0] = True
    for i in range(n):
        if not reach[i]:
            continue
        # 弱片段
        for tok in _WEAK_TOKENS:
            if text.startswith(tok, i):
                reach[i + len(tok)] = True
        # 3 位以上连续（abc / 123 / 890）
        for src in _ALNUM_SEQ:
            for direction in (src, src[::-1]):
                run = 0
                while i + run < n and text[i + run] in direction:
                    pos = direction.find(text[i + run])
                    if pos < 0:
                        break
                    if run > 0:
                        prev = direction.find(text[i + run - 1])
                        if prev < 0 or pos != prev + 1:
                            break
                    run += 1
                    if run >= 3:
                        reach[i + run] = True
        # 键盘行连续（qwe / asd / zxc）
        for row in _KEYBOARD_ROWS:
            for direction in (row, row[::-1]):
                run = 0
                while i + run < n and text[i + run] in direction:
                    pos = direction.find(text[i + run])
                    if pos < 0:
                        break
                    if run > 0:
                        prev = direction.find(text[i + run - 1])
                        if prev < 0 or pos != prev + 1:
                            break
                    run += 1
                    if run >= 3:
                        reach[i + run] = True
    if reach[n]:
        return True
    # 常见变体：「弱主体 + 1~2 位尾巴」，如 12345678a / admin888x。
    # 只放宽尾巴长度，主体必须仍然全部是弱片段，否则会误伤正常密码。
    return bool(reach[n - 1] or reach[n - 2])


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
    # 键盘连续/字母数字递推。
    # 门槛从 10 降到 8 之后，像 abc12345 / qwer1234 / 1234abcd 这类
    # 8 位密码刚好能过关，而它们全在公开字典的前几名。
    # 只靠“常见密码表”挡不住无穷的变体，这里用递推规律兜一层。
    if _is_sequential(lower) or _is_all_weak_tokens(lower):
        return "这个密码是连续字符或常见片段组合，太容易被猜中，请换一个"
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
CREDIT_COST_VIDEO_SECOND = 2
EMAIL_VERIFY_WELCOME_CREDITS = 10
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
  email_verified_at TEXT,
  password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'pending',
  adult_allowed INTEGER NOT NULL DEFAULT 0,
  is_member INTEGER NOT NULL DEFAULT 0,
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
  created_at TEXT NOT NULL,
  credits_bonus INTEGER NOT NULL DEFAULT 0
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
CREATE TABLE IF NOT EXISTS oauth_identities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  subject TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  email TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  last_login_at TEXT,
  UNIQUE(provider, subject)
);
CREATE INDEX IF NOT EXISTS idx_oauth_user ON oauth_identities(user_id);
CREATE TABLE IF NOT EXISTS oauth_states (
  state TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  link_user_id INTEGER,
  link_session_hash TEXT
);
CREATE TABLE IF NOT EXISTS verification_sends (
  request_id TEXT PRIMARY KEY,
  address_key TEXT NOT NULL,
  ip_key TEXT NOT NULL,
  sent_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS verification_time ON verification_sends(sent_at);
CREATE INDEX IF NOT EXISTS verification_address ON verification_sends(address_key, sent_at);
CREATE INDEX IF NOT EXISTS verification_ip ON verification_sends(ip_key, sent_at);
CREATE TABLE IF NOT EXISTS account_email_tokens (
  token_hash TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('register', 'verify', 'reset')),
  email TEXT NOT NULL,
  user_id INTEGER,
  expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_account_email_tokens_address ON account_email_tokens(email, kind);
CREATE TABLE IF NOT EXISTS member_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  resolved_at TEXT,
  resolved_by INTEGER
);
CREATE TABLE IF NOT EXISTS library_favorites (
  user_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  item_key TEXT NOT NULL,
  PRIMARY KEY (user_id, kind, item_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_member_req_pending
  ON member_requests(user_id) WHERE status='pending';
CREATE INDEX IF NOT EXISTS idx_member_req_status ON member_requests(status, created_at);
"""


def job_credit_cost(route: str, count: int, video_seconds: float = 0, *,
                    image_unit_cost: int = CREDIT_COST_IMAGE) -> int:
    """Credits charged for one submitted job."""
    if route == "i2v":
        return max(1, int(video_seconds * CREDIT_COST_VIDEO_SECOND + 0.5))
    return max(1, int(count) * image_unit_cost)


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
            if "email_verified_at" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN email_verified_at TEXT")
            self._fill_missing_uids(con)
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_uid ON users(uid)")
            if "adult_allowed" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN adult_allowed INTEGER NOT NULL DEFAULT 0")
            # 会员：管理员手动开关，无到期概念。
            # 会员是两项权益（去水印、无审查）的唯一前置条件；无审查另外要本人
            # 确认过 18+ 声明。adult_allowed 是旧规则留下的列，已不参与判断。
            if "is_member" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN is_member INTEGER NOT NULL DEFAULT 0")
            if "paid_member" not in cols:
                con.execute("ALTER TABLE users ADD COLUMN paid_member INTEGER NOT NULL DEFAULT 0")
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
            # 兑换码从“只能免审”扩成“免审 + 送积分”。
            # 用 ALTER 而不是重建表：已有兑换码作废成本很高。
            icols = {row[1] for row in con.execute("PRAGMA table_info(invites)").fetchall()}
            if "credits_bonus" not in icols:
                con.execute("ALTER TABLE invites ADD COLUMN credits_bonus INTEGER NOT NULL DEFAULT 0")
            ocols = {row[1] for row in con.execute("PRAGMA table_info(oauth_states)")}
            if "link_user_id" not in ocols:
                con.execute("ALTER TABLE oauth_states ADD COLUMN link_user_id INTEGER")
            if "link_session_hash" not in ocols:
                con.execute("ALTER TABLE oauth_states ADD COLUMN link_session_hash TEXT")

    @staticmethod
    def _row(row) -> dict | None:
        result = dict(row) if row else None
        if result is not None and "is_member" in result:
            result["is_member"] = bool(result["is_member"] or result.get("paid_member"))
        return result

    def set_paid_member(self, user_id: int, allowed: bool) -> None:
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET paid_member=? WHERE id=?", (int(allowed), user_id))
            if not allowed:
                con.execute("UPDATE sessions SET adult_unlocked=0 WHERE user_id=? AND NOT EXISTS "
                            "(SELECT 1 FROM users WHERE id=? AND is_member=1)", (user_id, user_id))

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
            return self._insert_user(con, email, generate_password_hash(str(password)), display_name,
                                     role, status, quota_mb, adult_allowed=adult_allowed, credits=credits)

    def _insert_user(self, con, email, password_hash, display_name, role, status, quota_mb,
                     *, adult_allowed=0, credits=0, verified=False, approved=False):
        now = utcnow()
        cur = con.execute("""
            INSERT INTO users (uid, email, password_hash, display_name, role, status,
                               adult_allowed, credits, storage_quota_mb, created_at,
                               email_verified_at, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (self._free_uid(con), email, password_hash, str(display_name).strip() or email, role,
              status, int(bool(adult_allowed)), int(credits), quota_mb, now,
              now if verified else None, now if approved else None))
        return dict(con.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone())

    def _grant_email_verify_bonus(self, con, user_id: int) -> int:
        """首次通过邮箱验证时送 10 积分，同一账号只送一次。"""
        if con.execute(
            "SELECT 1 FROM credit_ledger WHERE user_id=? AND reason='email_verify_bonus'",
            (int(user_id),),
        ).fetchone():
            return 0
        self._ledger(con, int(user_id), EMAIL_VERIFY_WELCOME_CREDITS, "email_verify_bonus")
        return EMAIL_VERIFY_WELCOME_CREDITS

    @staticmethod
    def verification_wait(con, address_key, ip_key, now):
        def times(column, value):
            return [r[0] for r in con.execute(
                f"SELECT sent_at FROM verification_sends WHERE {column}=? AND sent_at>? ORDER BY sent_at",
                (value, now - 3600))]
        address = times("address_key", address_key)
        network = times("ip_key", ip_key)
        hourly = max((hits[-10] + 3600 for hits in (address, network) if len(hits) >= 10), default=0)
        deadline = max(hourly, address[-1] + 60 if address else 0)
        return {"retry_after": max(0, math.ceil(deadline - now)), "hourly": hourly > now}

    def verification_status(self, email, ip):
        with self.connect() as con:
            return self.verification_wait(con, _token_hash(email), _token_hash(ip), time.time())

    def dispatch_verification(self, config, user, ip):
        email = user["email"]
        address_key, ip_key = _token_hash(email), _token_hash(ip)
        token = secrets.token_urlsafe(32)
        request_id = _token_hash(token)
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            now = time.time()
            wait = self.verification_wait(con, address_key, ip_key, now)
            if wait["retry_after"]:
                return False, wait
            con.execute("DELETE FROM verification_sends WHERE sent_at<=?", (now - 3600,))
            con.execute("INSERT INTO verification_sends VALUES (?, ?, ?, ?)",
                        (request_id, address_key, ip_key, now))
            con.execute("DELETE FROM account_email_tokens WHERE expires_at<=?", (now,))
            con.execute("INSERT INTO account_email_tokens VALUES (?, 'verify', ?, ?, ?)",
                        (request_id, email, user["id"], now + account_mail.ACTION_TTL["verify"]))
            wait = self.verification_wait(con, address_key, ip_key, now)
        if account_mail.dispatch(config, "verify", email, token):
            return True, wait
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM verification_sends WHERE request_id=?", (request_id,))
            con.execute("DELETE FROM account_email_tokens WHERE token_hash=?", (request_id,))
        return False, None

    def issue_email_token(self, kind, email, user_id=None):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM account_email_tokens WHERE expires_at<=?", (now,))
            con.execute("INSERT INTO account_email_tokens VALUES (?, ?, ?, ?, ?)",
                        (_token_hash(token), kind, email, user_id, now + account_mail.ACTION_TTL[kind]))
        return token

    @staticmethod
    def _email_token(con, kind, token):
        if not EMAIL_TOKEN.fullmatch(token):
            return None
        return con.execute("""
            SELECT * FROM account_email_tokens WHERE token_hash=? AND kind=? AND expires_at>?
        """, (_token_hash(token), kind, time.time())).fetchone()

    def registration_email(self, token):
        with self.connect() as con:
            row = self._email_token(con, "register", token)
            return row["email"] if row else None

    def register_account(self, email, password, display_name, invite_code, *, registration_token=""):
        password_hash = generate_password_hash(password)
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            verified = bool(registration_token)
            if verified:
                row = self._email_token(con, "register", registration_token)
                if not row or row["email"] != email:
                    raise ValueError(INVALID_EMAIL_LINK)
            invite_needs_verification = False
            try:
                invite = self._claim_invite(con, invite_code, email_verified=verified)
            except InviteEmailVerificationRequired:
                invite = None
                invite_needs_verification = True
            activate = bool(verified)
            user = self._insert_user(con, email, password_hash, display_name, "user",
                                     "active" if activate else "pending", DEFAULT_STORAGE_QUOTA_MB,
                                     verified=verified, approved=activate)
            if verified:
                self._grant_email_verify_bonus(con, user["id"])
            bonus = int(invite["credits_bonus"]) if invite else 0
            if bonus > 0:
                self._ledger(con, user["id"], bonus, "invite_register")
            con.execute("DELETE FROM account_email_tokens WHERE kind='register' AND email=?", (email,))
            user = dict(con.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
            return user, bonus, invite_needs_verification

    def confirm_email_and_reward(self, token, user_id) -> tuple[dict | None, bool, int]:
        """验证邮箱；若仍为待审核则直接开通，首次验证赠送 10 积分。"""
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = self._email_token(con, "verify", token)
            if not row or row["user_id"] != user_id:
                return None, False, 0
            existing = con.execute(
                "SELECT status, email_verified_at FROM users WHERE id=? AND email=? AND status!='blocked'",
                (row["user_id"], row["email"]),
            ).fetchone()
            if not existing:
                return None, False, 0
            now = utcnow()
            was_unverified = existing["email_verified_at"] is None
            was_pending = existing["status"] == "pending"
            con.execute("""
                UPDATE users
                SET email_verified_at=COALESCE(email_verified_at, ?),
                    status=CASE WHEN status='pending' THEN 'active' ELSE status END,
                    approved_at=CASE WHEN status='pending' THEN COALESCE(approved_at, ?) ELSE approved_at END
                WHERE id=? AND email=? AND status!='blocked'
            """, (now, now, row["user_id"], row["email"]))
            con.execute("DELETE FROM account_email_tokens WHERE kind='verify' AND user_id=?", (row["user_id"],))
            credits_added = self._grant_email_verify_bonus(con, row["user_id"]) if was_unverified else 0
            fresh = dict(con.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone())
            return fresh, bool(was_pending and fresh["status"] == "active"), credits_added

    def confirm_account_email(self, token, user_id):
        user, _, _ = self.confirm_email_and_reward(token, user_id)
        return user

    def reset_password_by_email(self, token, password):
        with self.connect() as con:
            row = self._email_token(con, "reset", token)
        if not row:
            return None, ""
        user = self.get_user(row["user_id"])
        if (not user or user["email"] != row["email"] or not user["email_verified_at"]
                or user["status"] == "blocked" or not has_usable_password(user["password_hash"])):
            return None, ""
        problem = password_problem(password, user["email"], user["display_name"])
        if problem:
            return None, problem
        password_hash = generate_password_hash(password)
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            if not self._email_token(con, "reset", token):
                return None, ""
            changed = con.execute("""
                UPDATE users SET password_hash=?
                WHERE id=? AND email=? AND email_verified_at IS NOT NULL
                  AND status!='blocked' AND password_hash=?
            """, (password_hash, user["id"], user["email"], user["password_hash"]))
            if not changed.rowcount:
                return None, ""
            con.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            con.execute("DELETE FROM oauth_states WHERE link_user_id=?", (user["id"],))
            con.execute("DELETE FROM account_email_tokens WHERE kind='reset' AND user_id=?", (user["id"],))
            return user, ""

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
        if not has_usable_password(user.get("password_hash")):
            return None
        if check_password_hash(user["password_hash"], str(password)):
            return user
        return None

    def list_users(self) -> list[dict]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT id,uid,email,display_name,role,status,adult_allowed,adult_ack_version,"
                "is_member,paid_member,credits,storage_quota_mb,created_at "
                "FROM users ORDER BY id").fetchall()
        return [self._row(r) for r in rows]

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

    def count_admins(self) -> int:
        with self.connect() as con:
            row = con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()
        return int(row[0]) if row else 0

    def delete_user(self, user_id: int) -> dict | None:
        """彻底删除账号，返回被删的那一行；不存在返回 None。

        只动 users 和它的登录附属数据。名下的任务、文件、素材、提示词
        在 app 层（这里拿不到路径），由调用方先清干净再调这里；
        审计日志和积分流水**故意保留** —— 删掉就等于这个人从没存在过，
        出了事无从追查。用户主键是 AUTOINCREMENT，不会被新账号复用，
        所以流水里的 user_id 不会指到别人身上。
        """
        uid = int(user_id)
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not row:
                return None
            user = dict(row)
            con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            con.execute("DELETE FROM oauth_identities WHERE user_id=?", (uid,))
            con.execute("DELETE FROM oauth_states WHERE link_user_id=?", (uid,))
            con.execute("DELETE FROM account_email_tokens WHERE user_id=?", (uid,))
            con.execute("DELETE FROM member_requests WHERE user_id=?", (uid,))
            con.execute("DELETE FROM library_favorites WHERE user_id=?", (uid,))
            con.execute("DELETE FROM users WHERE id=?", (uid,))
        return user

    # ---------- 会员申请（用户发请求，管理员审批）----------

    def request_membership(self, user_id: int, note: str = "") -> dict:
        """用户提交开通会员的申请。

        幂等：已经在排队就返回那条，不重复造记录。
        唯一索引 idx_member_req_pending 从数据库层面再兜一层，
        避免两个标签页同时点出两条待审。
        """
        uid = int(user_id)
        now = utcnow()
        with self.lock, self.connect() as con:
            row = con.execute(
                "SELECT * FROM member_requests WHERE user_id=? AND status='pending' "
                "ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
            if row:
                return dict(row)
            cur = con.execute(
                "INSERT INTO member_requests (user_id, status, note, created_at) "
                "VALUES (?, 'pending', ?, ?)",
                (uid, str(note or "")[:200], now))
            return dict(con.execute(
                "SELECT * FROM member_requests WHERE id=?", (cur.lastrowid,)).fetchone())

    def pending_membership_request(self, user_id: int) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute(
                "SELECT * FROM member_requests WHERE user_id=? AND status='pending' "
                "ORDER BY id DESC LIMIT 1", (int(user_id),)).fetchone())

    def list_membership_requests(self, status: str = "pending", limit: int = 100) -> list[dict]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT r.*, u.uid AS user_uid, u.email AS user_email, "
                "u.status AS user_status, u.is_member AS user_is_member "
                "FROM member_requests r LEFT JOIN users u ON u.id = r.user_id "
                "WHERE r.status=? ORDER BY r.created_at DESC LIMIT ?",
                (str(status), max(1, min(500, int(limit))))).fetchall()
        return [dict(r) for r in rows]

    def resolve_membership_request(self, request_id: int, approve: bool,
                                   admin_id: int) -> dict | None:
        """审批。同意则直接开通会员；拒绝只改状态。

        只处理 pending 的记录：重复点击不会重复开通。
        """
        rid = int(request_id)
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM member_requests WHERE id=?", (rid,)).fetchone()
            if not row or row["status"] != "pending":
                return None
            new_status = "approved" if approve else "rejected"
            con.execute(
                "UPDATE member_requests SET status=?, resolved_at=?, resolved_by=? WHERE id=?",
                (new_status, utcnow(), int(admin_id), rid))
            uid = int(row["user_id"])
            if approve:
                con.execute("UPDATE users SET is_member=1 WHERE id=?", (uid,))
        return {"id": rid, "user_id": uid, "status": new_status}

    def member_request_state(self, user_id: int, is_member: bool) -> dict:
        """给 /api/auth/me 用的状态汇总，前端只读这一个字段。"""
        if is_member:
            return {"status": "member", "can_request": False}
        return {"status": "purchase_required", "can_request": False, "can_purchase": True}

    def set_member(self, user_id: int, member: bool) -> None:
        """开通/取消会员。

        无审查完全挂在会员上，所以取消会员就等于立刻失去无审查，
        不需要另外动别的标记。顺手把遗留的 adult_allowed 清零，
        纯粹是别让数据库里留一个会被误读的旧值。
        """
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET is_member=? WHERE id=?",
                        (1 if member else 0, int(user_id)))
            if not member:
                con.execute("UPDATE users SET adult_allowed=0 WHERE id=?", (int(user_id),))
                con.execute("UPDATE sessions SET adult_unlocked=0 WHERE user_id=?", (int(user_id),))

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
            con.execute("DELETE FROM account_email_tokens WHERE kind='reset' AND user_id=?", (user_id,))
    # ---- 社交登录（OAuth）身份 ----

    def oauth_identity(self, provider: str, subject: str) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute(
                "SELECT * FROM oauth_identities WHERE provider=? AND subject=?",
                (str(provider), str(subject))).fetchone())

    def list_oauth_identities(self, user_id: int) -> list[dict]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT provider, email, created_at, last_login_at FROM oauth_identities "
                "WHERE user_id=? ORDER BY created_at", (int(user_id),)).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _link_oauth(con, provider, subject, user_id, email):
        now = utcnow()
        return bool(con.execute(
            "INSERT INTO oauth_identities (provider, subject, user_id, email, created_at, last_login_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(provider, subject) DO UPDATE SET "
            "email=excluded.email, last_login_at=excluded.last_login_at "
            "WHERE oauth_identities.user_id=excluded.user_id",
            (provider, subject, user_id, email, now, now)).rowcount)

    def link_oauth(self, provider: str, subject: str, user_id: int, email: str = "") -> bool:
        """绑定社交账号。同一个 (provider, subject) 重复登录只更新时间，不拆成两条。"""
        with self.lock, self.connect() as con:
            return self._link_oauth(con, provider, subject, user_id, email)

    def bind_oauth_session(self, provider, profile, user_id, token):
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            user = con.execute("""
                SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token_hash=? AND s.expires_at>? AND u.id=? AND u.status!='blocked'
            """, (_token_hash(token), utcnow(), user_id)).fetchone()
            if not user:
                return "session_expired"
            if user["email"] != profile["email"]:
                return "email_mismatch"
            existing = con.execute(
                "SELECT subject FROM oauth_identities WHERE user_id=? AND provider=? AND subject!=?",
                (user_id, provider, profile["subject"])).fetchone()
            if existing or not self._link_oauth(con, provider, profile["subject"], user_id, profile["email"]):
                return "identity_in_use"
            return "linked"

    def unlink_oauth(self, provider: str, subject: str, user_id: int) -> bool:
        with self.lock, self.connect() as con:
            cur = con.execute(
                "DELETE FROM oauth_identities WHERE provider=? AND subject=? AND user_id=?",
                (str(provider), str(subject), int(user_id)))
            return cur.rowcount > 0

    def create_oauth_user(self, email: str, display_name: str = "",
                          status: str = "pending", role: str = "user") -> dict:
        """社交登录新建的账号：不要求密码，写哨兵值。

        不能复用 create_user：那个会跑 password_problem，而这里的用户
        根本没输过密码（密码由 GitHub/Google 那边管）。
        """
        email = str(email).strip().lower()
        if "@" not in email:
            raise ValueError("邮箱不合法")
        if role not in ("admin", "user") or status not in ("pending", "active", "blocked"):
            raise ValueError("非法角色或状态")
        quota_mb = 0 if role == "admin" else DEFAULT_STORAGE_QUOTA_MB
        with self.lock, self.connect() as con:
            return self._insert_user(con, email, OAUTH_NO_PASSWORD, display_name, role, status, quota_mb)

    def register_oauth_identity(self, provider, profile):
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            existing = con.execute(
                "SELECT u.* FROM users u JOIN oauth_identities o ON o.user_id=u.id "
                "WHERE o.provider=? AND o.subject=?", (provider, profile["subject"])).fetchone()
            if existing:
                return dict(existing), False
            if con.execute("SELECT 1 FROM users WHERE email=?", (profile["email"],)).fetchone():
                return None, False
            user = self._insert_user(con, profile["email"], OAUTH_NO_PASSWORD, profile["name"],
                                     "user", "pending", DEFAULT_STORAGE_QUOTA_MB)
            if not self._link_oauth(con, provider, profile["subject"], user["id"], profile["email"]):
                raise sqlite3.IntegrityError("OAuth identity already linked")
            return user, True

    # ---- OAuth state（防登录 CSRF / 防重放）----

    def new_oauth_state(self, provider: str, ttl: int = 600, *, link_user_id=None, session_token="") -> str:
        state = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now,))
            con.execute(
                "INSERT INTO oauth_states (state, provider, created_at, expires_at, link_user_id, link_session_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (state, str(provider), now, now + int(ttl), link_user_id,
                 _token_hash(session_token) if link_user_id else None))
        return state

    def consume_oauth_state(self, state: str, provider: str) -> bool:
        return self.take_oauth_state(state, provider) is not None

    def take_oauth_state(self, state: str, provider: str) -> dict | None:
        now = time.time()
        with self.lock, self.connect() as con:
            row = con.execute("DELETE FROM oauth_states WHERE state=? RETURNING *", (state,)).fetchone()
            if row and row["provider"] == provider and row["expires_at"] > now:
                return dict(row)
            return None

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
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None or int(row["credits"]) < amount:
                return False
            self._ledger(con, user_id, -amount, "job_reserve", job_id)
            return True

    def refund_credits(self, user_id, amount, job_id) -> None:
        if int(amount) > 0:
            with self.lock, self.connect() as con:
                con.execute("BEGIN IMMEDIATE")
                if con.execute(
                    "SELECT 1 FROM credit_ledger WHERE user_id=? AND job_id=? AND reason='job_refund'",
                    (user_id, job_id),
                ).fetchone():
                    return
                self._ledger(con, user_id, int(amount), "job_refund", job_id)

    def create_session(self, user_id, ip="", user_agent="", *, expected_password_hash=None):
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(timespec="seconds")
        with self.lock, self.connect() as con:
            if expected_password_hash is not None:
                con.execute("BEGIN IMMEDIATE")
                user = con.execute("SELECT 1 FROM users WHERE id=? AND password_hash=? AND status!='blocked'",
                                   (user_id, expected_password_hash)).fetchone()
                if not user:
                    return None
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

    # ---------- 无审查内容确认 ----------
    # 现在这套「本人声明」就是门禁的一半：会员 + adult_ack_version 跟上当前版本
    # 才能看无审查内容（另一半是会员身份，见 adult_access_for()）。
    # 为什么让用户自己声明而不是管理员逐人审批：开通会员即获得这项权益，
    # 该拦的是没确认过 18+ 的人，不是等管理员点头的人。
    def adult_ack_info(self, user_id: int) -> dict:
        """本人的 18+ 声明状态。needs_ack 为真表示还没在当前版本上确认过。"""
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

    def create_invite(self, created_by, uses_left=1, expires_at=None,
                      credits_bonus=0) -> str:
        """生成兑换码。

        每个码**只能用一次**（用户明确要求：一次一用）。
        uses_left 参数保留只为兼容旧调用，实际恒为 1 ——
        一个码能被多人用等于它可以被无限转发，积分归属也说不清。
        想给多人用就生成多个码，各码独立叠加。
        """
        code = secrets.token_urlsafe(9)
        bonus = max(0, int(credits_bonus or 0))
        with self.lock, self.connect() as con:
            con.execute(
                "INSERT INTO invites (code, created_by, uses_left, expires_at, created_at, credits_bonus) "
                "VALUES (?, ?, 1, ?, ?, ?)",
                (code, created_by, expires_at, utcnow(), bonus),
            )
        return code

    def consume_invite(self, code: str) -> dict | None:
        """用掉一次，返回该兑换码（含 credits_bonus）。无效则 None。

        返回 dict 而不是 bool：调用方需要知道送多少积分。
        用 `if invited:` 判断真假的老代码不受影响。
        """
        with self.lock, self.connect() as con:
            return self._consume_invite(con, code)

    @staticmethod
    def _consume_invite(con, code):
        code = str(code or "").strip()
        if not code:
            return None
        row = con.execute("""
            UPDATE invites SET uses_left=uses_left-1
            WHERE code=? AND uses_left>0 AND credits_bonus>0
              AND (NULLIF(expires_at, '') IS NULL OR expires_at>=?) RETURNING *
        """, (code, utcnow())).fetchone()
        return dict(row) if row else None

    def _claim_invite(self, con, code, *, email_verified):
        code = str(code or "").strip()
        if not code:
            return None
        if not email_verified:
            needs_verification = con.execute("""
                SELECT 1 FROM invites WHERE code=? AND uses_left>0 AND credits_bonus>0
                  AND (NULLIF(expires_at, '') IS NULL OR expires_at>=?)
            """, (code, utcnow())).fetchone()
            if needs_verification:
                raise InviteEmailVerificationRequired
        return self._consume_invite(con, code)

    def redeem_invite(self, user_id: int, code: str) -> dict | None:
        """Redeem a credit gift without changing account status or membership."""
        with self.lock, self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            user = con.execute("SELECT status, email_verified_at FROM users WHERE id=?", (user_id,)).fetchone()
            if not user or user["status"] == "blocked":
                return None
            got = self._claim_invite(con, code, email_verified=bool(user["email_verified_at"]))
            if not got:
                return None
            bonus = int(got["credits_bonus"])
            if bonus > 0:
                self._ledger(con, user_id, bonus, "invite_redeem")
            return {"code": got["code"], "credits_bonus": bonus}

    def list_invites(self) -> list[dict]:
        with self.connect() as con:
            rows = con.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def revoke_invite(self, code: str) -> None:
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM invites WHERE code=?", (code,))

    def get_invite(self, code: str) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute(
                "SELECT * FROM invites WHERE code=?", (str(code),)).fetchone())

    def invite_exists(self, code: str) -> bool:
        return self.get_invite(code) is not None

    def set_invite_bonus(self, code: str, bonus: int) -> None:
        with self.lock, self.connect() as con:
            con.execute("UPDATE invites SET credits_bonus=? WHERE code=?",
                        (max(0, int(bonus)), str(code)))

    def set_invite_uses(self, code: str, uses_left: int) -> None:
        """只能设 0（停用）或 1（可用）。一码一用，没有“用几次”这回事。"""
        value = 1 if int(uses_left) > 0 else 0
        with self.lock, self.connect() as con:
            con.execute("UPDATE invites SET uses_left=? WHERE code=?",
                        (value, str(code)))

    def release_invite(self, code: str) -> None:
        """把已被消耗的一次退回去。

        用于注册中途失败（如并发撞邮箱）：先 consume 再 create，
        后者失败时不退还就是用户白烧一个码。
        只在码还存在时加一，避免异常路径凭空造次数。
        """
        code = str(code or "").strip()
        if not code:
            return
        with self.lock, self.connect() as con:
            row = con.execute("SELECT uses_left FROM invites WHERE code=?", (code,)).fetchone()
            if row is None:
                return
            con.execute("UPDATE invites SET uses_left=uses_left+1 WHERE code=?", (code,))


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


# ---- 社交登录（OAuth 2.0）----
# 只接两个 provider，都是标准的 authorization code 流程。不引第三方库：
# 只要换 token + 读一个用户信息接口，标准库的 urllib 就够，少一个依赖少一处供应链风险。
OAUTH_CALLBACK_PATH = "/api/auth/oauth/{provider}/callback"

OAUTH_PROVIDERS = {
    "github": {
        "label": "GitHub",
        "authorize": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "scope": "read:user user:email",
        "id_env": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
    },
    "google": {
        "label": "Google",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": "openid email profile",
        "id_env": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    },
}


def oauth_base_url() -> str:
    """回调地址的固定前缀。

    不从 request.host 拼：Host 头是客户端可控的，拿它拼 redirect_uri
    等于让攻击者决定 code 往哪送。必须写死环境变量。
    """
    return (os.environ.get("OAUTH_BASE_URL", "https://artcat.uk").strip()
            or "https://artcat.uk").rstrip("/")


def oauth_client(provider: str) -> dict | None:
    """配齐了 client_id / secret 才算开启。没配就是 None，前端连按钮都不渲染。"""
    spec = OAUTH_PROVIDERS.get(str(provider))
    if not spec:
        return None
    cid = os.environ.get(spec["id_env"][0], "").strip()
    secret = os.environ.get(spec["id_env"][1], "").strip()
    if not cid or not secret:
        return None
    return {"provider": str(provider), "client_id": cid, "client_secret": secret,
            "label": spec["label"], "authorize": spec["authorize"],
            "token": spec["token"], "scope": spec["scope"]}


def oauth_enabled_providers() -> list[str]:
    return [name for name in OAUTH_PROVIDERS if oauth_client(name)]


def oauth_redirect_uri(provider: str) -> str:
    return oauth_base_url() + OAUTH_CALLBACK_PATH.format(provider=provider)


def _oauth_http_json(url: str, data: dict | None = None, headers: dict | None = None,
                     timeout: float = 15.0):
    """返回解析后的 JSON。注意 GitHub 的 /user/emails 返回的是**数组**，
    所以这里不能限定成 dict。"""
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "imggen-studio")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw or "{}")


def oauth_fetch_profile(provider: str, code: str, redirect_uri: str) -> dict:
    """用 code 换 token，再换 {subject, email, name}。

    email 必须是 provider 已验证过的：否则任何人只要在别人的 GitHub 账号里
    填一个你的邮箱，就能通过“邮箱相同就绑定”接管你的账号。
    """
    client = oauth_client(provider)
    if not client:
        raise RuntimeError("该登录方式未配置")
    token_payload = _oauth_http_json(client["token"], {
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "code": code,
        "redirect_uri": redirect_uri,
    })
    if not isinstance(token_payload, dict):
        raise RuntimeError("换取访问令牌失败")
    access = str(token_payload.get("access_token") or "")
    if not access:
        raise RuntimeError("换取访问令牌失败")
    auth = {"Authorization": "Bearer " + access}

    if provider == "github":
        who = _oauth_http_json("https://api.github.com/user", headers=auth)
        emails = _oauth_http_json("https://api.github.com/user/emails", headers=auth)
        if not isinstance(who, dict):
            raise RuntimeError("GitHub 用户信息格式异常")
        if not isinstance(emails, list):
            raise RuntimeError("GitHub 邮箱列表格式异常")
        verified = [e for e in emails if isinstance(e, dict)
                    and e.get("verified") and e.get("email")]
        pick = next((e for e in verified if e.get("primary")), verified[0] if verified else None)
        if not pick:
            raise RuntimeError("GitHub 账号没有已验证的邮箱")
        subject = str(who.get("id") or "")
        if not subject:
            raise RuntimeError("GitHub 没有返回用户 ID")
        return {"subject": subject,
                "email": str(pick["email"]).strip().lower(),
                "name": str(who.get("name") or who.get("login") or "").strip()}

    who = _oauth_http_json("https://openidconnect.googleapis.com/v1/userinfo", headers=auth)
    if not isinstance(who, dict):
        raise RuntimeError("Google 用户信息格式异常")
    subject = str(who.get("sub") or "")
    email = str(who.get("email") or "").strip().lower()
    if not subject or not email:
        raise RuntimeError("Google 没有返回用户标识")
    if str(who.get("email_verified")).lower() not in ("true", "1"):
        raise RuntimeError("Google 账号邮箱未验证")
    return {"subject": subject, "email": email,
            "name": str(who.get("name") or "").strip()}


def oauth_fail_redirect(reason: str):
    """失败一律回登录页带一个短错误码。不直接把异常原文放 URL（会被写进日志/浏览器历史）。"""
    return redirect("/login?oauth_error=" + urllib.parse.quote(str(reason)))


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


def adult_access_for(user: dict | None) -> bool:
    """无审查的完整开通条件（单一事实源）。

    两个条件必须同时成立：
      1. 会员（is_member）—— 无审查是会员权益，开通会员即可自助开启
      2. 本人确认过 18+ 声明（adult_ack_version 跟上当前版本）
    管理员恒放行：他们要逐条标注提示词，不能卡在自己身上。

    为什么不再要管理员逐人授权：用户明确要求「开通会员就等于可以自己
    允许无审查内容」。多一道人工审批，会员交完钱还得等人点头，
    而真正该拦的是没确认过 18+ 的人 —— 那一步由本人声明负责。

    `users.adult_allowed` 是旧规则的遗留列，现在不参与判断；
    留着只为历史留痕，别再拿它当门禁（两处判条件必然漂移）。

    app.py 的 _adult_access() 和这里的 _public_user() 都调它。
    任何一处自己重写条件，都会出现“接口放行、界面隐藏”或反过来的偏差。
    """
    if not user:
        return False
    if user.get("role") == "admin":
        return True
    if not user.get("is_member"):
        return False
    return int(user.get("adult_ack_version") or 0) >= ADULT_ACK_VERSION


def can_remove_watermark(user: dict | None) -> bool:
    """能否拿无印图（会员权益）。管理员同样恒放行。"""
    return bool(user) and (user.get("role") == "admin" or bool(user.get("is_member")))


def _member_request_state(user: dict) -> dict:
    """会员申请状态。给 _public_user 用。

    _public_user 是模块级函数，拿不到 store 实例，从 current_app.extensions 取。
    取不到（比如离线调用）就当作没申请过 —— 只影响文案，不影响权限。
    """
    is_member_now = bool(user.get("role") == "admin" or user.get("is_member"))
    if is_member_now:
        return {"status": "member", "can_request": False}
    return {"status": "purchase_required", "can_request": False, "can_purchase": True}


def _public_user(user: dict) -> dict:
    """对外只给 6 位随机 ID：顺序主键会暴露注册先后和用户总数。"""
    out = {
        k: user[k]
        for k in ("email", "display_name", "role", "status", "adult_allowed", "is_member",
                  "credits", "storage_quota_mb")
        if k in user
    }
    public_id = user.get("uid") or user.get("id")
    out["id"] = public_id
    out["uid"] = public_id
    # 会员标志归一成 bool，避免前端拿到 0/1 写错判断
    out["is_member"] = bool(user.get("is_member"))
    out["adult_allowed"] = bool(user.get("adult_allowed"))
    # 无审查实际可用 = 会员 + 管理员授权 + 已确认 18+（管理员恒放行）。
    # 前端只读这一个字段做界面判断，不要在别处再拼一遍条件，
    # 否则会和后端 _adult_access() 漂移（已经踩过一次）。
    out["adult_access"] = adult_access_for(user)
    # 会员申请状态：none / pending / member。
    # 前端只读这一个字段定按钮文案，不要自己再拼条件。
    out["member_request"] = _member_request_state(user)
    # 只用社交登录的账号没有密码，前端要把“改密码”换成“设置密码”。
    out["has_password"] = has_usable_password(user.get("password_hash"))
    out["email_verified"] = bool(user.get("email_verified_at"))
    return out


def _duplicate_email_message(user: dict | None) -> str:
    """邮箱已存在时告诉用户具体原因与下一步。

    只说「注册失败」等于没说：用户不知道是邮箱重复、密码不合格还是验证没过。
    这里按账号状态分三种，每种都给出可执行的下一步。
    """
    status = (user or {}).get("status")
    if status == "blocked":
        return "这个邮箱的账号已被停用，请联系管理员"
    if status == "pending":
        return "这个邮箱已经注册过，请验证邮箱激活账号。"
    if account_mail.enabled() and (user or {}).get("email_verified_at"):
        return "这个邮箱已经注册过了，请直接登录，或在登录页找回密码。"
    return "这个邮箱已经注册过了，请直接登录；忘记密码请联系管理员重置"


def create_auth_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("auth", __name__, url_prefix="/api/auth")

    @bp.get("/public-config")
    def public_config():
        """前端需要的东西（无敏感信息）。Turnstile 未配时返回空串，页面就不渲染控件。"""
        site_key, secret = turnstile_keys()
        return jsonify({
            "turnstile_site_key": site_key if secret else "",
            # 没配 client_id/secret 的 provider 不出现在列表里，前端就不画按钮。
            # 这样“接不接社交登录”只看 .env，不用改代码、不用发版。
            "oauth_providers": oauth_enabled_providers(),
            "email_enabled": account_mail.enabled(),
        })

    @bp.after_request
    def private_auth_response(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    def mail_config():
        if not account_mail.enabled():
            return None
        try:
            return account_mail.configuration()
        except (OSError, ValueError):
            current_app.logger.error("Account email is enabled but its Resend configuration is incomplete")
            return None

    def mail_rate(kind, address):
        return (_rate_allowed("account-mail:" + kind + ":" + client_ip(), limit=10, window=3600)
                and _rate_allowed("account-mail:" + kind + ":" + _token_hash(address),
                                  limit=3, window=3600))

    def form_data():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def unavailable():
        return jsonify({"error": "邮箱服务暂不可用，请稍后再试"}), 503

    @bp.post("/email/registration")
    def start_email_registration():
        config = mail_config()
        if not config:
            return unavailable()
        data = form_data()
        email = str(data.get("email") or "").strip().lower()
        if len(email) > 254 or not EMAIL_ADDRESS.fullmatch(email):
            return jsonify({"error": "请输入有效的邮箱地址"}), 400
        if not mail_rate("register", email):
            return jsonify({"error": "发送过于频繁，请稍后再试"}), 429
        if turnstile_enabled() and not turnstile_verify(str(data.get("turnstile_token") or ""), client_ip()):
            return jsonify({"error": "人机验证未通过，请重试"}), 400
        def prepare_registration():
            if not store.get_user_by_email(email):
                return store.issue_email_token("register", email)
            return None

        if not account_mail.dispatch(config, "register", email, prepare=prepare_registration):
            return unavailable()
        return jsonify({"message": "如果该邮箱可以注册，我们会发送邮件。请打开邮件中的链接设置密码。"}), 202

    @bp.post("/email/registration-details")
    def email_registration_details():
        if not account_mail.enabled():
            return unavailable()
        email = store.registration_email(str(form_data().get("token") or ""))
        if not email:
            return jsonify({"error": INVALID_EMAIL_LINK}), 400
        return jsonify({"email": email})

    @bp.get("/security")
    @login_required
    def security_settings():
        return jsonify({"email_enabled": account_mail.enabled(),
                        "verification_wait": None if g.user["email_verified_at"] else
                            store.verification_status(g.user["email"], client_ip()),
                        "providers": oauth_enabled_providers(),
                        "linked": [row["provider"] for row in store.list_oauth_identities(g.user["id"])]})

    @bp.post("/verify-email/send")
    @login_required
    @csrf_required
    def send_email_verification():
        config = mail_config()
        if not config:
            return unavailable()
        user = g.user
        if user["status"] == "blocked":
            return jsonify({"error": "当前账号无法验证邮箱"}), 403
        if user["email_verified_at"]:
            return jsonify({"message": "邮箱已验证"})
        sent, wait = store.dispatch_verification(config, user, client_ip())
        if not wait:
            return unavailable()
        if not sent:
            return jsonify({"error": "请等待倒计时结束后重发", **wait}), 429, {"Retry-After": str(wait["retry_after"])}
        return jsonify({"message": "验证邮件已提交发送，请打开邮件中的链接确认。", **wait}), 202

    @bp.post("/verify-email/confirm")
    @login_required
    @csrf_required
    def verify_email():
        if not account_mail.enabled():
            return unavailable()
        if not _rate_allowed("email-confirm:" + client_ip(), limit=20):
            return jsonify({"error": "操作过于频繁，请稍后再试"}), 429
        user, activated, credits_added = store.confirm_email_and_reward(
            str(form_data().get("token") or ""), g.user["id"]
        )
        if not user:
            return jsonify({"error": INVALID_EMAIL_LINK}), 400
        detail_parts = []
        if activated:
            detail_parts.append("activated=1")
        if credits_added > 0:
            detail_parts.append(f"+{credits_added} 积分")
        store.audit(user, "auth.verify_email", user["uid"], " ".join(detail_parts), client_ip())
        return jsonify({
            "ok": True,
            "activated": activated,
            "credits_added": credits_added,
            "user": _public_user(user),
        })

    @bp.post("/forgot-password")
    def forgot_password():
        config = mail_config()
        if not config:
            return unavailable()
        email = str(form_data().get("email") or "").strip().lower()

        def prepare_reset():
            user = store.get_user_by_email(email)
            if (user and user["email_verified_at"] and user["status"] != "blocked"
                    and has_usable_password(user["password_hash"])):
                return store.issue_email_token("reset", email, user["id"])
            return None

        if len(email) <= 254 and EMAIL_ADDRESS.fullmatch(email) and mail_rate("reset", email):
            account_mail.dispatch(config, "reset", email, prepare=prepare_reset)
        return jsonify({"message": RECOVERY_NOTICE}), 202

    @bp.post("/reset-password")
    def reset_password():
        config = mail_config()
        if not config:
            return unavailable()
        if not _rate_allowed("email-reset:" + client_ip(), limit=10):
            return jsonify({"error": "操作过于频繁，请稍后再试"}), 429
        data = form_data()
        user, problem = store.reset_password_by_email(
            str(data.get("token") or ""), str(data.get("password") or ""))
        if not user:
            return jsonify({"error": problem or INVALID_EMAIL_LINK}), 400
        store.audit(user, "auth.reset_password", user["uid"], "", client_ip())
        account_mail.dispatch(config, "changed", user["email"])
        return jsonify({"ok": True})

    @bp.post("/register")
    def register():
        ip = client_ip()
        if not _rate_allowed("register:" + ip, limit=5):
            return jsonify({"error": "注册过于频繁，请稍后再试"}), 429
        data = form_data()
        registration_token = str(data.get("registration_token") or "")
        if not registration_token and turnstile_enabled() and not turnstile_verify(str(data.get("turnstile_token") or ""), ip):
            return jsonify({"error": "人机验证未通过，请重试"}), 400
        email = str(data.get("email") or "").strip().lower()
        password = str(data.get("password") or "")
        name = str(data.get("display_name") or "").strip()
        if len(email) > 254 or not EMAIL_ADDRESS.fullmatch(email):
            return jsonify({"error": "邮箱格式不正确"}), 400
        if registration_token and store.registration_email(registration_token) != email:
            return jsonify({"error": INVALID_EMAIL_LINK}), 400
        problem = password_problem(password, email, name)
        if problem:
            return jsonify({"error": problem}), 400
        existing = store.get_user_by_email(email)
        if existing:
            # 以前这里只回一句“注册失败”，而那正好等于前端的兜底文案，
            # 用户看到的就是“失败但没有任何原因”。
            # 改成分状态说明：告诉他是哪个邮箱冲突、下一步该怎么做。
            return jsonify({"error": _duplicate_email_message(existing)}), 409
        invite_code = str(data.get("invite_code") or "").strip()
        try:
            user, bonus, invite_needs_verification = store.register_account(
                email, password, name, invite_code, registration_token=registration_token)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except sqlite3.IntegrityError:
            # 并发注册同一邮箱：前面的预查通过了、插入时撞唯一索引。
            # 不接这个异常的话会 500，前端只会看到“注册失败”。
            # 码必须退回去，否则用户白烧一个邀请。
            duplicate = store.get_user_by_email(email)
            if not duplicate:
                raise
            return jsonify({"error": _duplicate_email_message(duplicate)}), 409
        store.audit(user, "auth.register", str(user.get("uid") or ""),
                    "status=%s credits=%d" % (user.get("status"), int(user.get("credits") or 0)), ip)
        # 兑换码带的额度走账本，不直接写 credits 字段 ——
        # 否则后台的积分明细里看不到这笔钱从哪来。
        if bonus > 0:
            store.audit(user, "invite.redeem", str(user.get("uid") or ""),
                        "register +%d 积分" % bonus, ip)
        verification_email_sent = False
        if user.get("status") == "pending" and not user.get("email_verified_at"):
            config = mail_config()
            if config:
                verification_email_sent, _ = store.dispatch_verification(config, user, ip)
        response = {"user": _public_user(user)}
        if invite_needs_verification:
            response["invite_requires_email_verification"] = True
        if verification_email_sent:
            response["verification_email_sent"] = True
        return jsonify(response), 201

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
        session = store.create_session(user["id"], ip, request.user_agent.string,
                                       expected_password_hash=user["password_hash"])
        if not session:
            return jsonify({"error": "邮箱或密码错误"}), 401
        token, csrf = session
        store.audit(user, "auth.login", str(user.get("uid") or ""),
                    (request.user_agent.string or "")[:120], ip)
        resp = jsonify({"user": _public_user(user), "csrf": csrf, "adult_unlocked": False})
        secure = request.is_secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax",
                        secure=secure, max_age=30 * 86400)
        return resp

    @bp.post("/redeem-invite")
    @login_required
    @csrf_required
    def redeem_invite():
        """登录后领取兑换码赠送积分，账号激活由邮箱验证负责。"""
        ip = client_ip()
        # 兑换码是 12 字符随机串，暴力猜不现实；限流只是防止有人拿脚本刷。
        if not _rate_allowed("redeem:" + str(g.user["id"]), limit=10, window=600):
            return jsonify({"error": "尝试过于频繁，请稍后再试"}), 429
        data = request.get_json(silent=True) or {}
        code = str(data.get("code") or "").strip()
        if not code:
            return jsonify({"error": "请输入兑换码"}), 400
        try:
            got = store.redeem_invite(g.user["id"], code)
        except InviteEmailVerificationRequired:
            return jsonify({"error": "领取兑换码赠送积分前请先验证邮箱。当前兑换码仍可使用。",
                            "code": "email_unverified"}), 403
        if not got:
            store.audit(g.user, "invite.redeem_fail", str(g.user.get("uid") or ""),
                        "code=%s" % code[:20], ip)
            return jsonify({"error": "兑换码无效、已用完或已过期"}), 400
        fresh = store.get_user(g.user["id"]) or g.user
        store.audit(fresh, "invite.redeem", str(fresh.get("uid") or ""),
                    "code=%s +%d 积分" % (got["code"][:20], got["credits_bonus"]), ip)
        return jsonify({"ok": True, "user": _public_user(fresh),
                        "credits_added": got["credits_bonus"]})

    @bp.get("/member-request")
    @login_required
    def my_member_request():
        """当前账号的会员申请状态。前端用它决定按钮文案。"""
        is_member_now = bool(g.user.get("role") == "admin" or g.user.get("is_member"))
        return jsonify(store.member_request_state(g.user["id"], is_member_now))

    @bp.post("/member-request")
    @login_required
    @csrf_required
    def request_membership():
        return jsonify({"error": "会员已改为直接购买开通", "code": "membership_purchase_required"}), 410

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
        # 社交登录建的账号没有密码，允许直接设一个（不需要旧密码）。
        if has_usable_password(g.user.get("password_hash")):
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

    @bp.post("/delete-account")
    @login_required
    @csrf_required
    def delete_account():
        """用户注销自己的账号：密码 + 把邮箱抄一遍，两样都要对。

        为什么这么严：删账号不可恢复，名下图片视频会一起删掉。
        一个误点的下拉菜单不该造成这种后果，所以要求“打一遍自己的邮箱”。

        最后一个管理员不许走这条路 —— 后台会再没人能进，
        想删只能先给别开一个管理员账号。
        """
        if g.user.get("role") == "admin" and store.count_admins() <= 1:
            return jsonify({"error": "你是唯一的管理员，先指定另一个管理员再注销"}), 400
        data = request.get_json(silent=True) or {}
        if str(data.get("confirm_email") or "").strip().lower() != str(g.user.get("email") or "").lower():
            return jsonify({"error": "邮箱不一致，请原样输入你的注册邮箱"}), 400
        # 社交登录建的账号没有密码：只能靠“抄邮箱”这一步确认，不能要求它输不存在的密码。
        if has_usable_password(g.user.get("password_hash")):
            password = str(data.get("password") or "")
            if not password or not check_password_hash(g.user["password_hash"], password):
                return jsonify({"error": "密码错误"}), 400
        uid = int(g.user["id"])
        label = "%s (%s)" % (g.user.get("uid") or uid, g.user.get("email") or "")
        # 先删内容再删账号：反过来的话账号没了、文件还在，就再也对不上是谁的了。
        purge = current_app.extensions.get("purge_user_content")
        try:
            stats = purge(uid) if callable(purge) else {}
        except RuntimeError as exc:
            # 内容还没删干净就不动账号：留着账号还能重试，删了就再也对不上人。
            return jsonify({"error": str(exc)}), 409
        store.delete_user(uid)
        store.audit(g.user, "user.self_delete", label,
                    "jobs=%s files=%s bytes=%s materials=%s prompts=%s" % (
                        stats.get("jobs", 0), stats.get("files", 0), stats.get("bytes", 0),
                        stats.get("materials", 0), stats.get("prompts", 0)), client_ip())
        token = request.cookies.get(SESSION_COOKIE, "")
        store.delete_session(token)
        resp = jsonify({"ok": True, "purged": stats})
        resp.delete_cookie(SESSION_COOKIE)
        return resp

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

    # ---- 社交登录 ----

    def oauth_authorization(provider, client, state, *, binding=False):
        params = {
            "client_id": client["client_id"],
            "redirect_uri": oauth_redirect_uri(provider),
            "response_type": "code",
            "scope": client["scope"],
            "state": state,
        }
        if provider == "github":
            params["allow_signup"] = "true"
        else:
            params["access_type"] = "online"
            params["prompt"] = "select_account"
        url = client["authorize"] + "?" + urllib.parse.urlencode(params)
        resp = jsonify({"url": url}) if binding else redirect(url)
        # state 同时写进 cookie：只存 DB 拦不住“把发起人自己的 callback 链接
        # 塞给受害者”的登录 CSRF，cookie 才能证明是这个浏览器发起的。
        resp.set_cookie(OAUTH_STATE_COOKIE, state, httponly=True, samesite="Lax",
                        secure=oauth_base_url().startswith("https://"),
                        max_age=600, path="/api/auth/oauth")
        return resp

    @bp.get("/oauth/<provider>/start")
    def oauth_start(provider):
        if not _rate_allowed("oauth:" + client_ip(), limit=20):
            return oauth_fail_redirect("too_many")
        client = oauth_client(provider)
        if not client:
            return oauth_fail_redirect("not_configured")
        return oauth_authorization(provider, client, store.new_oauth_state(provider))

    @bp.post("/oauth/<provider>/bind")
    @login_required
    @csrf_required
    def oauth_bind_start(provider):
        client = oauth_client(provider)
        if not client:
            return jsonify({"error": "该第三方登录暂不可用"}), 404
        user = g.user
        if user["status"] == "blocked":
            return jsonify({"error": "账号已停用"}), 403
        if not _rate_allowed(f"oauth-bind:{user['id']}:{client_ip()}", limit=6):
            return jsonify({"error": "操作过于频繁，请稍后再试"}), 429
        token = request.cookies.get(SESSION_COOKIE, "")
        if has_usable_password(user["password_hash"]):
            password = str(form_data().get("password") or "")
            if not password or not check_password_hash(user["password_hash"], password):
                return jsonify({"error": "请输入正确的当前密码"}), 403
        else:
            session = store._session_row(token)
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
            if not session or session["created_at"] < cutoff:
                return jsonify({"error": "请重新登录后再绑定第三方账号"}), 403
        state = store.new_oauth_state(provider, link_user_id=user["id"], session_token=token)
        return oauth_authorization(provider, client, state, binding=True)

    @bp.get("/oauth/<provider>/callback")
    def oauth_callback(provider):
        ip = client_ip()
        secure = oauth_base_url().startswith("https://")
        if not _rate_allowed("oauth_cb:" + ip, limit=30):
            return oauth_fail_redirect("too_many")
        if not oauth_client(provider):
            return oauth_fail_redirect("not_configured")
        state = str(request.args.get("state") or "")
        cookie_state = str(request.cookies.get(OAUTH_STATE_COOKIE, ""))
        code = str(request.args.get("code") or "")
        if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
            return oauth_fail_redirect("state_mismatch")
        intent = store.take_oauth_state(state, provider)
        if not intent:
            return oauth_fail_redirect("state_expired")
        link_user_id = intent["link_user_id"]

        def outcome(reason):
            return redirect("/?oauth_bind=" + reason) if link_user_id else oauth_fail_redirect(reason)

        if request.args.get("error"):
            return outcome("denied")
        if not code:
            return outcome("state_mismatch")
        session_token = request.cookies.get(SESSION_COOKIE, "")
        if link_user_id and not secrets.compare_digest(_token_hash(session_token), intent["link_session_hash"] or ""):
            return outcome("session_expired")

        try:
            profile = oauth_fetch_profile(provider, code, oauth_redirect_uri(provider))
        except Exception:  # noqa: BLE001
            current_app.logger.warning("oauth %s profile fetch failed", provider)
            return outcome("provider_error")

        if link_user_id:
            result = store.bind_oauth_session(provider, profile, link_user_id, session_token)
            if result == "linked":
                user = store.get_user(link_user_id)
                if user:
                    store.audit(user, "auth.oauth_bind", user["uid"], "provider=%s" % provider, ip)
            response = outcome(result)
            response.delete_cookie(OAUTH_STATE_COOKIE, path="/api/auth/oauth")
            return response

        identity = store.oauth_identity(provider, profile["subject"])
        user = store.get_user(int(identity["user_id"])) if identity else None
        if user is None:
            if not EMAIL_ADDRESS.fullmatch(profile["email"]) or len(profile["email"]) > 254:
                return oauth_fail_redirect("email_invalid")
            user, created = store.register_oauth_identity(provider, profile)
            if not user:
                return oauth_fail_redirect("account_exists")
            if created:
                store.audit(user, "auth.oauth_register", str(user.get("uid") or ""),
                            "provider=%s status=pending" % provider, ip)

        if user.get("status") == "blocked":
            return oauth_fail_redirect("blocked")
        if not store.link_oauth(provider, profile["subject"], user["id"], profile["email"]):
            return oauth_fail_redirect("account_exists")

        token, _csrf = store.create_session(user["id"], ip, request.user_agent.string)
        store.audit(user, "auth.oauth_login", str(user.get("uid") or ""),
                    (request.user_agent.string or "")[:120], ip)
        resp = redirect("/")
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax",
                        secure=secure, max_age=30 * 86400)
        resp.delete_cookie(OAUTH_STATE_COOKIE, path="/api/auth/oauth")
        return resp

    return bp


def create_admin_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("admin", __name__, url_prefix="/api/admin")

    def _audit(action: str, internal_id=None, detail: str = "") -> None:
        """审计一条。目标写邮箱而不写内部数字 ID：日志要给人看。"""
        target = ""
        # 空字符串不能当 id：int("") 会抱 ValueError，直接把接口打成 500。
        # 实测过：「生成兑换码」就是因为传了 "" 一直报错。
        if internal_id is not None and str(internal_id).strip() != "":
            try:
                row = store.get_user(int(internal_id)) or {}
            except (TypeError, ValueError):
                row = {}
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
            # 归一成前端能直接用布尔判断的形状：后台行渲染、
            # 以及“这一行到底还能不能看无审查”都用得上。
            row["is_member"] = bool(u.get("is_member"))
            row["adult_allowed"] = bool(u.get("adult_allowed"))
            row["adult_access"] = adult_access_for(u)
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

    @bp.post("/users/<user_id>/member")
    @admin_required
    @csrf_required
    def member(user_id):
        """开通/取消会员。取消时连带收回无审查（见 set_member 注释）。"""
        internal_id = _internal_id(user_id)
        data = request.get_json(silent=True) or {}
        enabled = bool(data.get("member"))
        store.set_member(internal_id, enabled)
        _audit("user.member", internal_id, "member=%s" % enabled)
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

    @bp.post("/users/<user_id>/delete")
    @admin_required
    @csrf_required
    def delete_account(user_id):
        """彻底删除一个账号，连带他名下的任务记录、图片视频、素材和提示词。

        二次确认靠“把该账号的邮箱原样抄一遍”——删除不可恢复，
        后台用户列表里全是并排的小按钮，一次误点不该毁掉一个人的作品。

        两条硬约束：
        - 不能删自己：删完当场被踢出登录，还得找别人救你；
        - 不能删最后一个管理员：后台会再没人能进。
        """
        internal_id = _internal_id(user_id)
        target = store.get_user(internal_id)
        if not target:
            abort(404, description="用户不存在")
        if internal_id == int(g.user["id"]):
            return jsonify({"error": "不能删除当前登录的账号"}), 400
        if target.get("role") == "admin" and store.count_admins() <= 1:
            return jsonify({"error": "这是最后一个管理员，删掉后没人能进后台"}), 400
        data = request.get_json(silent=True) or {}
        typed = str(data.get("confirm_email") or "").strip().lower()
        if typed != str(target.get("email") or "").strip().lower():
            return jsonify({"error": "确认邮箱不匹配", "email": target.get("email") or ""}), 400

        label = "%s (%s)" % (target.get("uid") or internal_id, target.get("email") or "")
        # 先删内容再删账号：账号先没了、文件却还在，就再也对不上是谁的了。
        purge = current_app.extensions.get("purge_user_content")
        try:
            stats = purge(internal_id) if callable(purge) else {}
        except RuntimeError as exc:
            # 内容还没删干净就不动账号：留着账号还能重试，删了就再也对不上人。
            return jsonify({"error": str(exc)}), 409
        store.delete_user(internal_id)
        # 这里不能走 _audit：它会按 id 去查 users，人已经删了，查不到。
        store.audit(g.user, "user.delete", label,
                    "jobs=%s files=%s bytes=%s materials=%s prompts=%s" % (
                        stats.get("jobs", 0), stats.get("files", 0), stats.get("bytes", 0),
                        stats.get("materials", 0), stats.get("prompts", 0)), client_ip())
        return jsonify({"ok": True, "deleted": {"uid": target.get("uid"),
                                                "email": target.get("email")},
                        "purged": stats})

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

    @bp.get("/member-requests")
    @admin_required
    def member_requests():
        return jsonify({"requests": [], "purchase_only": True})

    @bp.post("/member-requests/<int:req_id>/resolve")
    @admin_required
    @csrf_required
    def resolve_member_request(req_id):
        return jsonify({"error": "会员申请审核已停用，请通过购买开通", "code": "membership_purchase_required"}), 410

    @bp.get("/invites")
    @admin_required
    def list_invites():
        return jsonify({"invites": store.list_invites()})

    @bp.post("/invites")
    @admin_required
    @csrf_required
    def create_invite():
        """生成兑换码。一码一用，所以不接受 uses_left。

        想给多人用就生成多个码 —— 每个码独立计额度，叠加生效。
        """
        data = request.get_json(silent=True) or {}
        try:
            bonus = max(0, min(1000000, int(data.get("credits_bonus") or 0)))
        except (TypeError, ValueError):
            bonus = 0
        if bonus <= 0:
            return jsonify({"error": "兑换码赠送积分必须大于 0"}), 400
        code = store.create_invite(g.user["id"], 1, credits_bonus=bonus)
        _audit("invite.create", "", "credits=%d" % bonus)
        return jsonify({"code": code, "uses_left": 1, "credits_bonus": bonus}), 201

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

    @bp.post("/invites/<code>/update")
    @admin_required
    @csrf_required
    def update_invite(code):
        """改已生成兑换码的额度/剩余次数。

        为什么需要：额度是后加的功能，之前生成的老码都是 0。
        重新生成会作废链接，所以得能就地改。
        """
        data = request.get_json(silent=True) or {}
        if not store.invite_exists(code):
            return jsonify({"error": "兑换码不存在"}), 404
        changes = []
        if "credits_bonus" in data:
            try:
                bonus = max(0, min(1000000, int(data.get("credits_bonus") or 0)))
            except (TypeError, ValueError):
                return jsonify({"error": "积分额度必须是数字"}), 400
            if bonus <= 0:
                return jsonify({"error": "兑换码赠送积分必须大于 0"}), 400
            store.set_invite_bonus(code, bonus)
            changes.append("credits=%d" % bonus)
        if "uses_left" in data:
            try:
                uses = max(0, min(100, int(data.get("uses_left") or 0)))
            except (TypeError, ValueError):
                return jsonify({"error": "可用次数必须是数字"}), 400
            store.set_invite_uses(code, uses)
            changes.append("uses=%d" % uses)
        if not changes:
            return jsonify({"error": "没有要修改的内容"}), 400
        _audit("invite.update", "", "%s %s" % (str(code)[:20], " ".join(changes)))
        row = store.get_invite(code) or {}
        return jsonify({"ok": True, "invite": row})

    return bp
