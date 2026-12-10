"""无审查内容：只由管理员控制。

策略（用户明确要求）：用户侧没有开关，管理员在后台给账号开 `adult_allowed`
才能看无审查内容。所以这里要守的是：

1. 未授权的普通用户，服务端一律不给看 —— 前端隐藏按钮不算控制；
2. 授权立即生效，撤销立即生效，不需要用户做任何操作；
3. 管理员自己永远放行（要逐条标注提示词）；
4. 之前的会话级标志 / 确认版本不能再成为绕过路径。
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
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    app.register_blueprint(us.create_admin_blueprint(store))
    return app.test_client()


@pytest.fixture
def live_client():
    """真实主应用 + 真实 USER_STORE（/api/adult/* 与 _adult_access 都在这上面）。"""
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
    con.commit()
    con.close()


def make_user(created, role="user", adult_allowed=0):
    email = f"gate-{uuid.uuid4().hex[:10]}@example.invalid"
    u = studio.USER_STORE.create_user(email, GOOD, "G", role=role, status="active")
    if adult_allowed:
        studio.USER_STORE.set_adult_allowed(u["id"], True)
    created.append(email)
    return email, u


def login(client, created, role="user", adult_allowed=0):
    email, user = make_user(created, role, adult_allowed)
    client.post("/api/auth/login", json={"email": email, "password": GOOD})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    token = client.get_cookie("imggen_session").value
    # 重新取一次：make_user 返回的 dict 是授权前的快照，adult_allowed 还是旧值
    user = studio.USER_STORE.get_user(user["id"])
    return me, email, user, token


def access_as(token, user):
    """在请求上下文里跑真实的 _adult_access()。"""
    from flask import g
    with studio.app.test_request_context("/", headers={"Cookie": f"imggen_session={token}"}):
        g.user = user
        return studio._adult_access()


# ---------- 核心：管理员授权是唯一开关 ----------

def test_not_granted_cannot_access(live_client):
    client, created = live_client
    me, _, user, token = login(client, created, adult_allowed=0)
    assert access_as(token, user) is False


def test_granted_can_access_without_any_user_action(live_client):
    """授权即生效：不需要用户点开关、不需要会话解锁、不需要确认条款。"""
    client, created = live_client
    me, _, user, token = login(client, created, adult_allowed=1)
    assert access_as(token, user) is True


def test_revoking_grant_revokes_access_immediately(live_client):
    client, created = live_client
    me, email, user, token = login(client, created, adult_allowed=1)
    assert access_as(token, user) is True
    studio.USER_STORE.set_adult_allowed(user["id"], False)
    fresh = studio.USER_STORE.get_user_by_email(email)
    assert access_as(token, fresh) is False


def test_admin_role_always_allowed(live_client):
    client, created = live_client
    me, _, user, token = login(client, created, role="admin", adult_allowed=0)
    assert access_as(token, user) is True


# ---------- 旧路径不能再绕过 ----------

def test_session_flag_alone_does_not_grant_access(store, live_client):
    """以前 user 可以自助 unlock 拿到会话标志；现在那标志必须失效。"""
    client, created = live_client
    me, _, user, token = login(client, created, adult_allowed=0)
    store.set_session_adult(token, True)          # 伪造旧式解锁
    assert access_as(token, user) is False


def test_ack_record_alone_does_not_grant_access(live_client):
    """确认记录（旧流程残留）也不再是权限来源。"""
    client, created = live_client
    me, _, user, token = login(client, created, adult_allowed=0)
    studio.USER_STORE.record_adult_ack(user["id"], "203.0.113.9")
    assert access_as(token, user) is False


# ---------- 端点行为 ----------

def test_unlock_endpoint_refuses_ungranted_user(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, adult_allowed=0)
    r = client.post("/api/adult/unlock", json={},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403


def test_unlock_endpoint_ok_for_granted_user(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, adult_allowed=1)
    r = client.post("/api/adult/unlock", json={},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    assert r.get_json()["adult_unlocked"] is True


def test_lock_endpoint_cannot_override_admin_grant(live_client):
    """用户自己关不掉管理员的授权。"""
    client, created = live_client
    me, _, _, _ = login(client, created, adult_allowed=1)
    r = client.post("/api/adult/lock", headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    assert r.get_json()["adult_unlocked"] is True


# ---------- 管理员在后台开关 ----------

def test_admin_toggles_grant_through_api(client, store):
    store.create_user("adm@example.invalid", GOOD, "A", role="admin", status="active")
    u = store.create_user("tgt@example.invalid", GOOD, "T", status="active")
    client.post("/api/auth/login", json={"email": "adm@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    assert u["adult_allowed"] == 0
    r = client.post(f"/api/admin/users/{u['uid']}/adult", json={"allowed": True},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert store.get_user(u["id"])["adult_allowed"] == 1


def test_non_admin_cannot_grant(client, store):
    store.create_user("me@example.invalid", GOOD, "M", status="active")
    victim = store.create_user("vic@example.invalid", GOOD, "V", status="active")
    client.post("/api/auth/login", json={"email": "me@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post(f"/api/admin/users/{victim['uid']}/adult", json={"allowed": True},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403
    assert store.get_user(victim["id"])["adult_allowed"] == 0


# ---------- 用户列表不再显示确认状态 ----------

def test_admin_user_list_has_no_ack_noise(client, store):
    """确认流程已移除，列表不该再出现“未确认”这种永远不变的字样。"""
    store.create_user("adm2@example.invalid", GOOD, "A", role="admin", status="active")
    store.create_user("u2@example.invalid", GOOD, "U", status="active")
    client.post("/api/auth/login", json={"email": "adm2@example.invalid", "password": GOOD})
    rows = client.get("/api/admin/users").get_json()["users"]
    assert all("adult_ack_at" not in r for r in rows)
