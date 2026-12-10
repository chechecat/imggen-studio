"""无审查内容的确认门禁（自我声明 + 服务端留痕）。

必须说清它是什么、不是什么：
- 是：用户必须显式确认，确认写进用户档案（时间 / IP / 条款版本），管理员可查；
      直接打接口而不带 acknowledged 会被拒，所以前端 confirm() 被绕过也没用。
- 不是：年龄核实。真正核实年龄需要证件 KYC，本项目没有也不应该自行收集证件。

测试说明：/api/adult/* 挂在 app.py 主应用上，而 auth blueprint 闭包了 USER_STORE。
混用两个 store 会让 login() 与 login_required 看到不同的库，所以统一用真实
USER_STORE，邮箱取唯一值，teardown 删干净。
"""
import uuid

import pytest
from flask import Flask

import app as studio
import user_system as us

GOOD = "Field-Note-7q4v"


@pytest.fixture
def store(tmp_path):
    s = us.UserStore(tmp_path / "app.db")
    s.init_db()
    return s


@pytest.fixture
def client(store):
    """纯 blueprint 应用：用于确认状态本身，不涉 app.py 的全局门禁。"""
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    app.register_blueprint(us.create_admin_blueprint(store))
    return app.test_client()


@pytest.fixture
def live_client():
    """真实主应用 + 真实 USER_STORE，带测试数据清理。"""
    studio.app.config["TESTING"] = True
    created = []
    client = studio.app.test_client()
    yield client, created
    con = studio.USER_STORE.connect()
    for email in created:
        row = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if row:
            con.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            con.execute("DELETE FROM users WHERE id=?", (row["id"],))
        con.execute("DELETE FROM auth_throttle WHERE key LIKE ?", (f"%{email}%",))
    con.commit()
    con.close()


def make_user(created, role="admin", adult_allowed=1):
    email = f"ack-{uuid.uuid4().hex[:10]}@example.invalid"
    u = studio.USER_STORE.create_user(email, GOOD, "A", role=role, status="active")
    if adult_allowed:
        studio.USER_STORE.set_adult_allowed(u["id"], True)
    created.append(email)
    return email


def do_login(client, created, role="admin", adult_allowed=1):
    email = make_user(created, role, adult_allowed)
    client.post("/api/auth/login", json={"email": email, "password": GOOD})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    return me, email


# ---------- 确认状态（纯 store 层） ----------

def test_new_user_needs_ack(store):
    u = store.create_user("n@example.invalid", GOOD, "N", status="active")
    info = store.adult_ack_info(u["id"])
    assert info["needs_ack"] is True
    assert info["ack_at"] is None


def test_record_ack_stores_time_ip_version(store):
    u = store.create_user("r@example.invalid", GOOD, "R", status="active")
    info = store.record_adult_ack(u["id"], "203.0.113.42")
    assert info["needs_ack"] is False
    assert info["ack_ip"] == "203.0.113.42"
    assert info["ack_version"] == us.ADULT_ACK_VERSION
    assert info["ack_at"]


def test_ack_version_bump_requires_reack(store, monkeypatch):
    u = store.create_user("v@example.invalid", GOOD, "V", status="active")
    store.record_adult_ack(u["id"], "203.0.113.1")
    assert store.adult_ack_info(u["id"])["needs_ack"] is False
    monkeypatch.setattr(us, "ADULT_ACK_VERSION", 2)
    assert store.adult_ack_info(u["id"])["needs_ack"] is True


def test_revoking_adult_permission_clears_ack(store):
    """关掉授权必须连同确认记录一起清：不能拿半年前的声明当现在的同意。"""
    u = store.create_user("c@example.invalid", GOOD, "C", status="active")
    store.set_adult_allowed(u["id"], True)
    store.record_adult_ack(u["id"], "203.0.113.9")
    assert store.adult_ack_info(u["id"])["needs_ack"] is False
    store.set_adult_allowed(u["id"], False)
    info = store.adult_ack_info(u["id"])
    assert info["needs_ack"] is True
    assert info["ack_at"] is None


# ---------- 接口层：真正的门禁在这里 ----------

def test_unlock_without_acknowledged_is_rejected(live_client):
    """关键：不传 acknowledged 一律 400 —— 绕过前端 confirm() 也过不去。"""
    client, created = live_client
    me, _ = do_login(client, created)
    r = client.post("/api/adult/unlock", json={},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "确认" in r.get_json()["error"]


def test_unlock_with_wrong_version_is_rejected(live_client):
    client, created = live_client
    me, _ = do_login(client, created)
    r = client.post("/api/adult/unlock",
                    json={"acknowledged": True, "ack_version": 99},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert r.get_json()["ack_version"] == us.ADULT_ACK_VERSION


def test_unlock_acknowledged_false_is_rejected(live_client):
    client, created = live_client
    me, _ = do_login(client, created)
    r = client.post("/api/adult/unlock",
                    json={"acknowledged": False,
                          "ack_version": us.ADULT_ACK_VERSION},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400


def test_unlock_with_correct_ack_succeeds_and_records(live_client):
    client, created = live_client
    me, _ = do_login(client, created)
    r = client.post("/api/adult/unlock",
                    json={"acknowledged": True,
                          "ack_version": us.ADULT_ACK_VERSION},
                    headers={"X-CSRF-Token": me["csrf"],
                             "CF-Connecting-IP": "203.0.113.77"})
    assert r.status_code == 200
    ack = r.get_json()["adult_ack"]
    assert ack["needs_ack"] is False
    assert ack["ack_ip"] == "203.0.113.77"


def test_unlock_requires_admin_granted_permission(live_client):
    """账号没有 adult_allowed 时，确认了也不给解锁。"""
    client, created = live_client
    me, _ = do_login(client, created, role="user", adult_allowed=0)
    r = client.post("/api/adult/unlock",
                    json={"acknowledged": True,
                          "ack_version": us.ADULT_ACK_VERSION},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403


def test_version_bump_revokes_existing_session_access(live_client, monkeypatch):
    """条款升版后：旧会话即使 adult_unlocked=1，也不能再看。

    这是最容易漏的一条：只在 unlock 时检查版本，升版并不会收回已发出的权限。
    """
    from flask import g

    from user_system import SESSION_COOKIE

    client, created = live_client
    me, email = do_login(client, created)
    csrf = me["csrf"]
    r = client.post("/api/adult/unlock",
                    json={"acknowledged": True,
                          "ack_version": us.ADULT_ACK_VERSION},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    token = client.get_cookie(SESSION_COOKIE).value
    user = studio.USER_STORE.get_user_by_email(email)

    def access_now():
        with studio.app.test_request_context("/", headers={
                "Cookie": f"{SESSION_COOKIE}={token}"}):
            g.user = user
            return studio._adult_access()

    assert access_now() is True          # 确认过、且会话已解锁
    monkeypatch.setattr(us, "ADULT_ACK_VERSION", us.ADULT_ACK_VERSION + 1)
    assert access_now() is False         # 升版后同一会话立刻失效


def test_terms_endpoint_returns_current_version(live_client):
    client, created = live_client
    do_login(client, created)
    data = client.get("/api/adult/terms").get_json()
    assert data["ack_version"] == us.ADULT_ACK_VERSION
    assert data["ack_text"] == us.ADULT_ACK_TEXT


def test_me_exposes_ack_state(client, store):
    store.create_user("m@example.invalid", GOOD, "M", status="active")
    client.post("/api/auth/login", json={"email": "m@example.invalid", "password": GOOD})
    me = client.get("/api/auth/me").get_json()
    assert me["adult_ack"]["needs_ack"] is True
    assert me["adult_ack"]["current_version"] == us.ADULT_ACK_VERSION


def test_admin_sees_ack_record_in_user_list(client, store):
    store.create_user("adminx@example.invalid", GOOD, "A", role="admin", status="active")
    u = store.create_user("seen@example.invalid", GOOD, "S", status="active")
    store.set_adult_allowed(u["id"], True)
    store.record_adult_ack(u["id"], "203.0.113.55")
    client.post("/api/auth/login", json={"email": "adminx@example.invalid", "password": GOOD})
    rows = client.get("/api/admin/users").get_json()["users"]
    row = next(x for x in rows if x["id"] == u["uid"])
    assert row["adult_ack_at"]
    assert row["adult_ack_ip"] == "203.0.113.55"
    assert row["adult_ack_version"] == us.ADULT_ACK_VERSION
