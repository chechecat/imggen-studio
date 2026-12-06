# User Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 imggen-studio 增加公开注册、审核、积分和按用户隔离的账号系统。

**Architecture:** 新增独立的 `user_system.py`（SQLite、密码哈希、session、邀请码、积分流水、权限装饰器、认证/管理员 blueprint），`app.py` 只负责注册 blueprint、登录门禁、任务归属和积分结算。现有 `jobs.json` 保留，任务增加 `owner_id`；素材元数据增加 `owner_id` / `visibility`。

**Tech Stack:** Flask、SQLite、Werkzeug password hashing、原生 JS、pytest。

## Global Constraints

- 公开注册必须启用 HTTPS；HTTP 下不开放注册。
- 不提供现金退款；只有系统执行失败才返还预扣积分。
- 新用户默认 0 积分；邀请码可直接激活，无邀请码进入 `pending`。
- 角色只有 `admin` / `user`；状态只有 `pending` / `active` / `blocked`。
- 初始管理员通过 `ADMIN_EMAIL` / `ADMIN_PASSWORD` 环境变量创建。
- 密码最少 8 位，使用 `werkzeug.security.generate_password_hash`。
- 普通用户只能看到自己的任务、结果、历史、收藏、私有素材；管理员可看全部。
- 不提交数据库、密钥、用户数据到仓库。

---

## File Structure

- Create: `user_system.py` — SQLite store、密码哈希、session、邀请码、积分、权限装饰器、认证/管理员 blueprint
- Create: `tests/test_user_system.py` — store + auth blueprint 单元测试
- Create: `tests/test_credits.py` — 积分和费用计算测试
- Create: `tests/test_visibility.py` — 任务/素材可见性测试
- Modify: `app.py` — 注册 blueprint、初始化数据库、登录门禁、任务 owner、积分预扣/返还、素材过滤
- Modify: `static/index.html` — 登录/注册、用户余额、管理后台、401 处理
- Create: `scripts/migrate_user_data.py` — 旧数据迁移和备份
- Modify: `README.md` — 用户系统配置、HTTPS、初始管理员、迁移说明

---

### Task 1: 用户存储层

**Files:**
- Create: `user_system.py`
- Test: `tests/test_user_system.py`

**Interfaces:**
- Produces: `UserStore(db_path)`，方法：
  - `init_db()`
  - `create_user(email, password, display_name, role="user", status="pending", credits=0) -> dict`
  - `get_user(user_id) -> dict | None`
  - `get_user_by_email(email) -> dict | None`
  - `set_status(user_id, status)`
  - `add_credits(user_id, delta, reason, job_id=None) -> int`
  - `reserve_credits(user_id, amount, job_id) -> bool`
  - `refund_credits(user_id, amount, job_id)`
  - `create_session(user_id, ip="", user_agent="") -> tuple[str, str]`（token, csrf）
  - `user_from_session(token) -> dict | None`
  - `delete_session(token)`
  - `delete_user_sessions(user_id)`
  - `create_invite(created_by, uses_left=1, expires_at=None) -> str`
  - `consume_invite(code) -> bool`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_user_system.py
import pytest
from user_system import UserStore


@pytest.fixture
def store(tmp_path):
    s = UserStore(tmp_path / "app.db")
    s.init_db()
    return s


def test_register_and_login(store):
    user = store.create_user("A@Example.com", "password123", "Alice", status="active")
    assert user["email"] == "a@example.com"
    assert store.get_user_by_email("a@example.com")["id"] == user["id"]
    assert store.authenticate("a@example.com", "password123")["id"] == user["id"]
    assert store.authenticate("a@example.com", "wrong") is None


def test_credits_reserve_and_refund(store):
    user = store.create_user("b@example.com", "password123", "Bob", status="active", credits=10)
    assert store.reserve_credits(user["id"], 4, "job-1") is True
    assert store.get_user(user["id"])["credits"] == 6
    store.refund_credits(user["id"], 4, "job-1")
    assert store.get_user(user["id"])["credits"] == 10


def test_invite_single_use(store):
    code = store.create_invite(created_by=1, uses_left=1)
    assert store.consume_invite(code) is True
    assert store.consume_invite(code) is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_user_system.py -q`
Expected: FAIL (`ModuleNotFoundError: user_system`) 或缺少方法。

- [ ] **Step 3: 实现 `user_system.py` 存储层**

```python
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'pending',
  credits INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  approved_at TEXT,
  approved_by INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  csrf_token TEXT NOT NULL,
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


class UserStore:
    def __init__(self, db_path: Path):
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

    def _row(self, row) -> dict | None:
        return dict(row) if row else None

    def create_user(self, email, password, display_name, role="user", status="pending", credits=0) -> dict:
        email = email.strip().lower()
        if len(password) < 8:
            raise ValueError("密码至少 8 位")
        if role not in ("admin", "user") or status not in ("pending", "active", "blocked"):
            raise ValueError("非法角色或状态")
        with self.lock, self.connect() as con:
            cur = con.execute(
                "INSERT INTO users (email, password_hash, display_name, role, status, credits, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (email, generate_password_hash(password), display_name.strip() or email, role, status, int(credits), utcnow()),
            )
            return self.get_user(cur.lastrowid)

    def get_user(self, user_id: int) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def get_user_by_email(self, email: str) -> dict | None:
        with self.connect() as con:
            return self._row(con.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone())

    def authenticate(self, email: str, password: str) -> dict | None:
        user = self.get_user_by_email(email)
        if user and user["status"] != "blocked" and check_password_hash(user["password_hash"], password):
            return user
        return None

    def set_status(self, user_id: int, status: str) -> None:
        if status not in ("pending", "active", "blocked"):
            raise ValueError("非法状态")
        with self.lock, self.connect() as con:
            con.execute("UPDATE users SET status=?, approved_at=CASE WHEN ?='active' THEN ? ELSE approved_at END WHERE id=?",
                        (status, status, utcnow(), user_id))
            if status == "blocked":
                con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def _ledger(self, con, user_id, delta, reason, job_id=None) -> int:
        row = con.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("用户不存在")
        balance = int(row["credits"]) + int(delta)
        if balance < 0:
            raise ValueError("余额不足")
        con.execute("UPDATE users SET credits=? WHERE id=?", (balance, user_id))
        con.execute("INSERT INTO credit_ledger (user_id, delta, balance_after, reason, job_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (user_id, int(delta), balance, reason, job_id, utcnow()))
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
            con.execute("INSERT INTO sessions (user_id, token_hash, csrf_token, expires_at, ip, user_agent, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (user_id, token_hash, csrf, expires, ip, user_agent, utcnow()))
        return token, csrf

    def user_from_session(self, token: str) -> dict | None:
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.connect() as con:
            row = con.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                              "WHERE s.token_hash=? AND s.expires_at>?", (token_hash, utcnow())).fetchone()
            return self._row(row)

    def delete_session(self, token: str) -> None:
        if not token:
            return
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int) -> None:
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def create_invite(self, created_by, uses_left=1, expires_at=None) -> str:
        code = secrets.token_urlsafe(9)
        with self.lock, self.connect() as con:
            con.execute("INSERT INTO invites (code, created_by, uses_left, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
                        (code, created_by, int(uses_left), expires_at, utcnow()))
        return code

    def consume_invite(self, code: str) -> bool:
        if not code:
            return False
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
            if not row or row["uses_left"] <= 0:
                return False
            if row["expires_at"] and row["expires_at"] < utcnow():
                return False
            con.execute("UPDATE invites SET uses_left=uses_left-1 WHERE code=?", (code,))
            return True
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_user_system.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add user_system.py tests/test_user_system.py
git commit -m "feat: add user store with sessions, invites and credits"
```

---

### Task 2: 认证 blueprint

**Files:**
- Modify: `user_system.py`
- Test: `tests/test_user_system.py`

**Interfaces:**
- Produces: `create_auth_blueprint(store) -> Blueprint`，路由：
  - `POST /api/auth/register`
  - `POST /api/auth/login`
  - `POST /api/auth/logout`
  - `GET /api/auth/me`
- Cookie 名：`imggen_session`；`me` 返回 `user` 和 `csrf`。

- [ ] **Step 1: 写失败测试**

```python
from flask import Flask
from user_system import UserStore, create_auth_blueprint


def make_client(tmp_path):
    store = UserStore(tmp_path / "app.db")
    store.init_db()
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(create_auth_blueprint(store))
    return app.test_client(), store


def test_register_pending_then_login(tmp_path):
    client, store = make_client(tmp_path)
    r = client.post("/api/auth/register", json={"email": "a@example.com", "password": "password123", "display_name": "Alice"})
    assert r.status_code == 201
    assert r.get_json()["user"]["status"] == "pending"
    assert client.post("/api/auth/login", json={"email": "a@example.com", "password": "password123"}).status_code == 200
    assert client.get("/api/auth/me").get_json()["user"]["email"] == "a@example.com"


def test_invite_registers_active(tmp_path):
    client, store = make_client(tmp_path)
    code = store.create_invite(created_by=1, uses_left=1)
    r = client.post("/api/auth/register", json={"email": "b@example.com", "password": "password123", "invite_code": code})
    assert r.get_json()["user"]["status"] == "active"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_user_system.py -q`
Expected: FAIL（没有 `create_auth_blueprint`）。

- [ ] **Step 3: 实现 blueprint**

在 `user_system.py` 增加：

```python
from functools import wraps
from flask import Blueprint, current_app, g, jsonify, request

SESSION_COOKIE = "imggen_session"


def _cookie_user(store):
    return store.user_from_session(request.cookies.get(SESSION_COOKIE, ""))


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        store = current_app.extensions["user_store"]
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


def create_auth_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("auth", __name__, url_prefix="/api/auth")

    @bp.post("/register")
    def register():
        data = request.get_json(silent=True) or {}
        email = str(data.get("email") or "").strip().lower()
        password = str(data.get("password") or "")
        display_name = str(data.get("display_name") or "").strip()
        if "@" not in email or len(password) < 8:
            return jsonify({"error": "邮箱或密码不合法"}), 400
        if store.get_user_by_email(email):
            return jsonify({"error": "注册失败"}), 409
        invited = store.consume_invite(str(data.get("invite_code") or ""))
        user = store.create_user(email, password, display_name,
                                 status="active" if invited else "pending")
        return jsonify({"user": {k: user[k] for k in ("id", "email", "display_name", "role", "status", "credits")}}), 201

    @bp.post("/login")
    def login():
        data = request.get_json(silent=True) or {}
        user = store.authenticate(str(data.get("email") or ""), str(data.get("password") or ""))
        if not user:
            return jsonify({"error": "邮箱或密码错误"}), 401
        token, csrf = store.create_session(user["id"], request.remote_addr or "", request.user_agent.string)
        resp = jsonify({"user": {k: user[k] for k in ("id", "email", "display_name", "role", "status", "credits")}, "csrf": csrf})
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax",
                        secure=request.is_secure, max_age=30 * 86400)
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
        return jsonify({"user": {k: user[k] for k in ("id", "email", "display_name", "role", "status", "credits")}})

    return bp
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_user_system.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add user_system.py tests/test_user_system.py
git commit -m "feat: add auth blueprint"
```

---

### Task 3: 管理员接口

**Files:**
- Modify: `user_system.py`
- Test: `tests/test_user_system.py`

**Interfaces:**
- Produces: `create_admin_blueprint(store) -> Blueprint`，所有路由要求 `admin`：
  - `GET /api/admin/users`
  - `POST /api/admin/users/<id>/approve`
  - `POST /api/admin/users/<id>/block`
  - `POST /api/admin/users/<id>/unblock`
  - `POST /api/admin/users/<id>/credits`（`{"delta": 10}`）
  - `POST /api/admin/users/<id>/reset-password`（`{"password": "..."}`）
  - `GET/POST /api/admin/invites`
  - `POST /api/admin/invites/<code>/revoke`

- [ ] **Step 1: 写失败测试**

```python
def test_admin_can_approve_and_credit(tmp_path):
    client, store = make_client(tmp_path)
    store.create_user("admin@example.com", "password123", "Admin", role="admin", status="active")
    client.post("/api/auth/login", json={"email": "admin@example.com", "password": "password123"})
    u = store.create_user("u@example.com", "password123", "User")
    assert client.post(f"/api/admin/users/{u['id']}/approve").status_code == 200
    assert client.post(f"/api/admin/users/{u['id']}/credits", json={"delta": 20}).status_code == 200
    assert store.get_user(u["id"])["credits"] == 20
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_user_system.py -q`
Expected: FAIL（404）。

- [ ] **Step 3: 实现 admin blueprint**

```python
def create_admin_blueprint(store: UserStore) -> Blueprint:
    bp = Blueprint("admin", __name__, url_prefix="/api/admin")

    @bp.get("/users")
    @admin_required
    def users():
        return jsonify({"users": store.list_users()})

    @bp.post("/users/<int:user_id>/approve")
    @admin_required
    def approve(user_id):
        store.set_status(user_id, "active")
        return jsonify({"ok": True})

    @bp.post("/users/<int:user_id>/block")
    @admin_required
    def block(user_id):
        store.set_status(user_id, "blocked")
        return jsonify({"ok": True})

    @bp.post("/users/<int:user_id>/unblock")
    @admin_required
    def unblock(user_id):
        store.set_status(user_id, "active")
        return jsonify({"ok": True})

    @bp.post("/users/<int:user_id>/credits")
    @admin_required
    def credits(user_id):
        data = request.get_json(silent=True) or {}
        try:
            delta = int(data.get("delta"))
        except (TypeError, ValueError):
            return jsonify({"error": "积分必须是整数"}), 400
        if delta == 0:
            return jsonify({"error": "积分不能为 0"}), 400
        try:
            balance = store.add_credits(user_id, delta, "admin")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "credits": balance})

    @bp.post("/users/<int:user_id>/reset-password")
    @admin_required
    def reset_password(user_id):
        data = request.get_json(silent=True) or {}
        password = str(data.get("password") or "")
        if len(password) < 8:
            return jsonify({"error": "密码至少 8 位"}), 400
        store.set_password(user_id, password)
        store.delete_user_sessions(user_id)
        return jsonify({"ok": True})

    @bp.get("/invites")
    @admin_required
    def list_invites():
        return jsonify({"invites": store.list_invites()})

    @bp.post("/invites")
    @admin_required
    def create_invite():
        data = request.get_json(silent=True) or {}
        uses = max(1, min(100, int(data.get("uses_left") or 1)))
        code = store.create_invite(g.user["id"], uses)
        return jsonify({"code": code, "uses_left": uses}), 201

    @bp.post("/invites/<code>/revoke")
    @admin_required
    def revoke_invite(code):
        store.revoke_invite(code)
        return jsonify({"ok": True})

    return bp
```

同时给 `UserStore` 增加以下方法：

```python
def list_users(self) -> list[dict]:
    with self.connect() as con:
        rows = con.execute("SELECT id,email,display_name,role,status,credits,created_at FROM users ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def set_password(self, user_id: int, password: str) -> None:
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    with self.lock, self.connect() as con:
        con.execute("UPDATE users SET password_hash=? WHERE id=?",
                    (generate_password_hash(password), user_id))


def list_invites(self) -> list[dict]:
    with self.connect() as con:
        rows = con.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def revoke_invite(self, code: str) -> None:
    with self.lock, self.connect() as con:
        con.execute("DELETE FROM invites WHERE code=?", (code,))
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_user_system.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add user_system.py tests/test_user_system.py
git commit -m "feat: add admin user management API"
```

---

### Task 4: 接入 Flask 应用与登录门禁

**Files:**
- Modify: `app.py:1-120`（初始化）
- Modify: `app.py:3265`（api_jobs）
- Modify: `app.py:3718`（out_file）
- Test: `tests/test_app_auth.py`

**Interfaces:**
- Consumes: `UserStore`, `create_auth_blueprint`, `create_admin_blueprint`, `login_required`
- Produces: `USER_STORE` 全局；`current_user()`；`/api/*` 未登录返回 401。

- [ ] **Step 1: 写失败测试**

```python
# tests/conftest.py
import pytest


@pytest.fixture
def client():
    import app as app_module
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


# tests/test_app_auth.py
def test_api_requires_login(client):
    r = client.get("/api/jobs")
    assert r.status_code == 401
```

> 集成测试应在一次性副本里运行，避免写入生产 `data/`；测试前备份 `data/app.db` 和 `data/jobs.json`。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_app_auth.py -q`
Expected: FAIL（返回 200）。

- [ ] **Step 3: 修改 `app.py`**

在 `app = Flask(...)` 后增加：

```python
import os
from user_system import UserStore, create_auth_blueprint, create_admin_blueprint, login_required

USER_STORE = UserStore(APP_DIR / "data" / "app.db")
USER_STORE.init_db()
app.extensions["user_store"] = USER_STORE
app.register_blueprint(create_auth_blueprint(USER_STORE))
app.register_blueprint(create_admin_blueprint(USER_STORE))

def bootstrap_admin():
    email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if email and password and not USER_STORE.get_user_by_email(email):
        USER_STORE.create_user(email, password, "管理员", role="admin", status="active")

bootstrap_admin()

@app.before_request
def require_login():
    if not request.path.startswith("/api/"):
        return None
    if request.path.startswith("/api/auth/"):
        return None
    user = USER_STORE.user_from_session(request.cookies.get("imggen_session", ""))
    if not user:
        return jsonify({"error": "未登录"}), 401
    g.user = user
    return None
```

`/out/<job_id>/<name>` 也必须在函数里检查：

```python
job = JOBS.get(job_id)
if not job:
    abort(404)
if job.get("owner_id") not in (None, g.user["id"]) and g.user["role"] != "admin":
    abort(403)
```

- [ ] **Step 4: 运行测试并通过**

Run: `pytest tests/test_app_auth.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add app.py tests/test_app_auth.py
git commit -m "feat: register auth and require login for api"
```

---

### Task 5: 任务、结果、历史按用户隔离

**Files:**
- Modify: `app.py:2660-2720`（job dict）
- Modify: `app.py:3265`（api_jobs）
- Modify: `app.py:3086`（api_job）
- Modify: `app.py:3160,3222,3718`（输入/缩略图/结果）
- Test: `tests/test_visibility.py`

**Interfaces:**
- Produces: `can_access_job(user, job) -> bool`
- Job 字段：`owner_id`
- 管理员可以访问全部；普通用户只能访问 `owner_id == user["id"]`。

- [ ] **Step 1: 写失败测试**

```python
from user_system import can_access_job

def test_job_visibility():
    assert can_access_job({"id": 1, "role": "user"}, {"owner_id": 1})
    assert not can_access_job({"id": 2, "role": "user"}, {"owner_id": 1})
    assert can_access_job({"id": 2, "role": "admin"}, {"owner_id": 1})
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_visibility.py -q`
Expected: FAIL（函数不存在）。

- [ ] **Step 3: 实现并接入**

在 `user_system.py` 增加：

```python
def can_access_job(user, job) -> bool:
    if not user or not job:
        return False
    if user.get("role") == "admin":
        return True
    return job.get("owner_id") == user.get("id")
```

在创建任务时：

```python
"owner_id": g.user["id"],
```

在 `api_jobs`、`api_job`、输入文件、out_thumb、`/out/...` 中统一调用 `can_access_job`，不通过返回 403/404。

旧任务迁移：启动时对没有 `owner_id` 的任务赋给初始管理员 id，并 `_save_jobs()`。

- [ ] **Step 4: 运行测试**

Run: `pytest tests/test_visibility.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add app.py user_system.py tests/test_visibility.py
git commit -m "feat: isolate jobs and outputs by owner"
```

---

### Task 6: 素材库公开/私有

**Files:**
- Modify: `app.py:1935-2050`（prompts）
- Modify: `app.py:1676-1800`（ref poses/portraits/costumes）
- Modify: `user_system.py`
- Test: `tests/test_visibility.py`

**Interfaces:**
- Produces: `material_visible(user, item) -> bool`
  - `visibility == "public"` 或 `owner_id == user["id"]` 或 `admin`
- 素材元数据字段：`owner_id`、`visibility`

- [ ] **Step 1: 写失败测试**

```python
from user_system import material_visible

def test_material_visibility():
    user = {"id": 2, "role": "user"}
    assert material_visible(user, {"visibility": "public", "owner_id": None})
    assert material_visible(user, {"visibility": "private", "owner_id": 2})
    assert not material_visible(user, {"visibility": "private", "owner_id": 1})
    assert material_visible({"id": 1, "role": "admin"}, {"visibility": "private", "owner_id": 2})
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_visibility.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现并过滤**

```python
def material_visible(user, item) -> bool:
    if not user or not item:
        return False
    if user.get("role") == "admin":
        return True
    if item.get("visibility", "public") == "public":
        return True
    return item.get("owner_id") == user.get("id")
```

- 提示词列表/详情/编辑/删除：加载 `prompt_meta.json` 后过滤；新建提示词写入 `owner_id=g.user["id"]`、`visibility="private"`。
- 头像/姿势/服装接口：同样按 `owner_id` / `visibility` 过滤。
- 管理员新增 `POST /api/admin/materials/publish`，把素材 `visibility` 改为 `public`。

- [ ] **Step 4: 运行测试**

Run: `pytest tests/test_visibility.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add app.py user_system.py tests/test_visibility.py
git commit -m "feat: add public and private material visibility"
```

---

### Task 7: 积分预扣、结算和系统失败返还

**Files:**
- Modify: `app.py:2375-2720`（提交任务）
- Modify: `app.py:263-340`（队列结束）
- Modify: `app.py:1234-1425`（任务结束）
- Create: `tests/test_credits.py`

**Interfaces:**
- Produces: `job_credit_cost(route, count, video_seconds) -> int`
- Job 字段：`credits_charged`、`credits_refunded`
- 系统失败自动返还；用户取消不返还。

- [ ] **Step 1: 写失败测试**

```python
from user_system import job_credit_cost

def test_job_cost():
    assert job_credit_cost("edit", 1, 0) == 1
    assert job_credit_cost("compose_none", 4, 0) == 4
    assert job_credit_cost("i2v", 1, 3) == 15
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_credits.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

```python
CREDIT_COST_IMAGE = 1
CREDIT_COST_VIDEO_SECOND = 5


def job_credit_cost(route, count, video_seconds) -> int:
    if route == "i2v":
        return max(1, int(round(float(video_seconds) * CREDIT_COST_VIDEO_SECOND)))
    return max(1, int(count) * CREDIT_COST_IMAGE)
```

提交前：

```python
cost = job_credit_cost(route, count, video_seconds)
if not USER_STORE.reserve_credits(g.user["id"], cost, job_id):
    return jsonify({"error": "积分不足"}), 402
job["credits_charged"] = cost
job["credits_refunded"] = False
```

在任务最终 `status` 变为 `failed` 且不是用户取消时：

```python
if job.get("credits_charged") and not job.get("credits_refunded"):
    USER_STORE.refund_credits(job["owner_id"], job["credits_charged"], job["id"])
    job["credits_refunded"] = True
    _save_jobs()
```

取消（`cancel=True`）不返还。管理员手动积分走 `add_credits(..., "admin")`。

- [ ] **Step 4: 运行测试**

Run: `pytest tests/test_credits.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add app.py user_system.py tests/test_credits.py
git commit -m "feat: reserve and refund credits for jobs"
```

---

### Task 8: 前端登录、余额和管理后台

**Files:**
- Modify: `static/index.html`
- Test: 手工浏览器验收

**Interfaces:**
- `GET /api/auth/me` 返回 `{user, csrf}` 或 401
- 登录后显示余额；管理员显示「管理后台」
- 401 时显示登录/注册覆盖层

- [ ] **Step 1: 加登录/注册覆盖层**

```html
<div id="auth-gate" class="auth-gate" hidden>
  <form id="auth-form">
    <h2 id="auth-title">登录</h2>
    <input id="auth-email" type="email" placeholder="邮箱" required>
    <input id="auth-password" type="password" placeholder="密码" required>
    <input id="auth-name" placeholder="昵称（注册）" hidden>
    <input id="auth-invite" placeholder="邀请码（可选）" hidden>
    <button type="submit">登录</button>
    <button type="button" id="auth-switch">没有账号？注册</button>
    <p id="auth-error"></p>
  </form>
</div>
```

- [ ] **Step 2: 加认证脚本**

```js
let currentUser = null;
let csrfToken = '';

async function refreshAuth() {
  const r = await fetch('api/auth/me');
  if (!r.ok) { showAuthGate(); return false; }
  const data = await r.json();
  currentUser = data.user;
  csrfToken = data.csrf || '';
  hideAuthGate();
  renderAccount();
  return true;
}

async function authSubmit(event) {
  event.preventDefault();
  const mode = $('#auth-title').textContent === '注册' ? 'register' : 'login';
  const body = {
    email: $('#auth-email').value.trim(),
    password: $('#auth-password').value,
    display_name: $('#auth-name').value.trim(),
    invite_code: $('#auth-invite').value.trim(),
  };
  const r = await fetch('api/auth/' + mode, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { $('#auth-error').textContent = data.error || '失败'; return; }
  await refreshAuth();
}
```

- [ ] **Step 3: 401 处理**

所有 `api()` 请求遇到 401 时调用 `showAuthGate()`；登录成功后重新加载当前视图。

- [ ] **Step 4: 管理后台**

新增 `#view-admin`，仅 `currentUser.role === 'admin'` 显示。页面调用：

- `/api/admin/users`
- `/api/admin/users/<id>/approve`
- `/api/admin/users/<id>/credits`
- `/api/admin/invites`

按钮操作后刷新列表。

- [ ] **Step 5: 手工验收**

- 未登录访问工作台 → 显示登录页
- 注册无邀请码 → 登录后提示待审核
- 管理员审批 → 用户可生成
- 余额显示正确；余额不足提示
- 普通用户看不到管理后台

- [ ] **Step 6: 提交**

```bash
git add static/index.html
git commit -m "feat: add auth and admin UI"
```

---

### Task 9: 迁移、文档和端到端验收

**Files:**
- Create: `scripts/migrate_user_data.py`
- Modify: `README.md`
- Test: 手工 + `pytest -q`

- [ ] **Step 1: 迁移脚本**

脚本完成：

1. 备份 `data/app.db`、`data/jobs.json`、`data/prompt_meta.json`、`data/ref_*`
2. 创建初始管理员（环境变量）
3. 给旧 job 补 `owner_id`
4. 给旧素材补 `visibility="public"`、`owner_id=None`

```python
# scripts/migrate_user_data.py
import json
import os
import shutil
import time
from pathlib import Path

from user_system import UserStore

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BACKUP = DATA / f"backup_user_migration_{int(time.time())}"


def backup():
    BACKUP.mkdir(parents=True, exist_ok=True)
    for rel in ("jobs.json", "prompt_meta.json", "app.db"):
        src = DATA / rel
        if src.exists():
            shutil.copy2(src, BACKUP / rel)
    for name in ("ref_poses", "ref_portraits", "ref_costumes"):
        src = DATA / name
        if src.is_dir():
            shutil.copytree(src, BACKUP / name)


def main():
    backup()
    store = UserStore(DATA / "app.db")
    store.init_db()
    email = os.environ["ADMIN_EMAIL"].strip().lower()
    password = os.environ["ADMIN_PASSWORD"]
    admin = store.get_user_by_email(email)
    if not admin:
        admin = store.create_user(email, password, "管理员", role="admin", status="active")
    jobs_path = DATA / "jobs.json"
    jobs = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.exists() else []
    for job in jobs:
        job.setdefault("owner_id", admin["id"])
    jobs_path.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")

    meta_path = DATA / "prompt_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    for entry in meta.values():
        entry.setdefault("owner_id", None)
        entry.setdefault("visibility", "public")
    if meta:
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"migrated {len(jobs)} jobs and {len(meta)} prompts; backup at {BACKUP}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: README**

增加：

- HTTPS 要求
- `ADMIN_EMAIL` / `ADMIN_PASSWORD`
- 注册/审核/积分说明
- 备份和迁移命令
- 不提供现金退款，只有系统失败返还积分

- [ ] **Step 3: 全量测试**

Run: `pytest -q`
Expected: PASS。

- [ ] **Step 4: 手工验收**

按 spec 第 11 节逐项检查：

- 邀请码注册直接 active
- 无邀请码 pending，不能生成
- 封禁后旧 session 失效
- 用户 A 看不到 B 的任务和私有素材
- 系统失败返还积分，用户取消不返还
- 管理员审批、充值、查看全部记录

- [ ] **Step 5: 提交**

```bash
git add scripts/migrate_user_data.py README.md
git commit -m "docs: document user system and migration"
```

---

## Self-Review

- Spec coverage：注册、审核、封禁、邀请码、积分、任务隔离、素材公开/私有、管理后台、迁移、测试均有对应任务。
- 无 TBD/占位符；Task 3 已展开全部管理员接口实现。
- 类型/命名：`UserStore`、`login_required`、`can_access_job`、`material_visible`、`job_credit_cost` 在各任务中一致。
