"""无审查内容的门禁：会员 + 管理员授权 + 本人 18+ 确认，三者缺一不可。

策略（用户明确要求）：
- 无审查是**会员权益**，非会员点按钮要提示"这是会员权益"；
- 会员也要管理员逐人勾开 `adult_allowed`；
- 首次开通需要本人确认 18+ 声明（`adult_ack_version` 跟上当前版本）；
- 管理员恒放行（要逐条标注提示词）。

要守住的四件事：
1. 未开通的普通用户，服务端一律不给看 —— 前端隐藏按钮不算控制；
2. 三个条件任一不满足就必须拒绝，不能只查其中一个；
3. 取消会员要连带收回无审查，否则会留下“非会员却仍能看”的破口；
4. 会话标志这类旧路径不能再成为绕过手段。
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


def make_user(created, role="user", member=False, adult_allowed=False, ack=False):
    email = f"gate-{uuid.uuid4().hex[:10]}@example.invalid"
    u = studio.USER_STORE.create_user(email, GOOD, "G", role=role, status="active")
    if member:
        studio.USER_STORE.set_member(u["id"], True)
    if adult_allowed:
        studio.USER_STORE.set_adult_allowed(u["id"], True)
    if ack:
        studio.USER_STORE.record_adult_ack(u["id"], "203.0.113.7")
    created.append(email)
    return email, u


def login(client, created, **kw):
    email, user = make_user(created, **kw)
    client.post("/api/auth/login", json={"email": email, "password": GOOD})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    token = client.get_cookie(us.SESSION_COOKIE).value
    # make_user 返回的是写入前的快照，重新读一次才是当前状态
    user = studio.USER_STORE.get_user(user["id"])
    return me, email, user, token


def access_as(token, user):
    from flask import g
    with studio.app.test_request_context("/", headers={"Cookie": f"{us.SESSION_COOKIE}={token}"}):
        g.user = user
        return studio._adult_access()


# ---------- 四个条件的组合 ----------

def test_plain_user_cannot_access(live_client):
    client, created = live_client
    _, _, user, token = login(client, created)
    assert access_as(token, user) is False


def test_member_alone_is_not_enough(live_client):
    """会员只是第一道门：没管理员授权仍然看不了。"""
    client, created = live_client
    _, _, user, token = login(client, created, member=True)
    assert access_as(token, user) is False


def test_member_with_grant_but_no_ack_is_not_enough(live_client):
    """授权了但没确认 18+，也不能看。"""
    client, created = live_client
    _, _, user, token = login(client, created, member=True, adult_allowed=True)
    assert access_as(token, user) is False


def test_all_three_conditions_grant_access(live_client):
    client, created = live_client
    _, _, user, token = login(client, created, member=True, adult_allowed=True, ack=True)
    assert access_as(token, user) is True


def test_grant_without_membership_is_not_enough(live_client):
    """有 adult_allowed 但已不是会员（比如会员被取消）→ 拒绝。"""
    client, created = live_client
    _, _, user, token = login(client, created, adult_allowed=True, ack=True)
    assert access_as(token, user) is False


def test_admin_role_always_allowed(live_client):
    client, created = live_client
    _, _, user, token = login(client, created, role="admin")
    assert access_as(token, user) is True


# ---------- 取消会员要连带收回 ----------

def test_revoking_membership_also_revokes_adult(live_client):
    client, created = live_client
    _, email, user, token = login(client, created, member=True, adult_allowed=True, ack=True)
    assert access_as(token, user) is True
    studio.USER_STORE.set_member(user["id"], False)
    fresh = studio.USER_STORE.get_user_by_email(email)
    assert fresh["adult_allowed"] == 0, "取消会员必须连带收回 adult_allowed"
    assert access_as(token, fresh) is False


def test_revoking_adult_grant_revokes_immediately(live_client):
    client, created = live_client
    _, email, user, token = login(client, created, member=True, adult_allowed=True, ack=True)
    assert access_as(token, user) is True
    studio.USER_STORE.set_adult_allowed(user["id"], False)
    fresh = studio.USER_STORE.get_user_by_email(email)
    assert access_as(token, fresh) is False


# ---------- 旧路径不能再绕过 ----------

def test_session_flag_alone_does_not_grant_access(store, live_client):
    client, created = live_client
    _, _, user, token = login(client, created)
    store.set_session_adult(token, True)
    assert access_as(token, user) is False


def test_ack_alone_does_not_grant_access(live_client):
    client, created = live_client
    _, _, user, token = login(client, created)
    studio.USER_STORE.record_adult_ack(user["id"], "203.0.113.9")
    assert access_as(token, user) is False


# ---------- /api/adult/ack 端点 ----------

def test_ack_endpoint_rejects_non_member(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, adult_allowed=True)
    r = client.post("/api/adult/ack", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403
    assert "会员" in r.get_json()["error"]


def test_ack_endpoint_rejects_member_without_grant(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, member=True)
    r = client.post("/api/adult/ack", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403
    assert "管理员" in r.get_json()["error"]


def test_ack_endpoint_grants_access_for_eligible_member(live_client):
    """会员 + 已授权，点一次确认就能看 —— 返回体里必须已经是可访问。"""
    client, created = live_client
    me, _, _, _ = login(client, created, member=True, adult_allowed=True)
    r = client.post("/api/adult/ack", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    body = r.get_json()
    assert body["adult_access"] is True
    assert body["adult_ack"]["needs_ack"] is False
    assert client.get("/api/auth/me").get_json()["user"]["adult_access"] is True


def test_unlock_endpoint_refuses_unqualified_user(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, member=True, adult_allowed=True)  # 差一个 ack
    r = client.post("/api/adult/unlock", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403


def test_unlock_endpoint_ok_when_all_conditions_met(live_client):
    client, created = live_client
    me, _, _, _ = login(client, created, member=True, adult_allowed=True, ack=True)
    r = client.post("/api/adult/unlock", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    assert r.get_json()["adult_unlocked"] is True


# ---------- 管理员后台 ----------

def test_admin_toggles_membership_through_api(client, store):
    store.create_user("adm@example.invalid", GOOD, "A", role="admin", status="active")
    u = store.create_user("tgt@example.invalid", GOOD, "T", status="active")
    client.post("/api/auth/login", json={"email": "adm@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    assert store.get_user(u["id"])["is_member"] == 0
    r = client.post(f"/api/admin/users/{u['uid']}/member", json={"member": True},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert store.get_user(u["id"])["is_member"] == 1
    r = client.post(f"/api/admin/users/{u['uid']}/member", json={"member": False},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert store.get_user(u["id"])["is_member"] == 0


def test_non_admin_cannot_grant_membership(client, store):
    store.create_user("me@example.invalid", GOOD, "M", status="active")
    victim = store.create_user("vic@example.invalid", GOOD, "V", status="active")
    client.post("/api/auth/login", json={"email": "me@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post(f"/api/admin/users/{victim['uid']}/member", json={"member": True},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403
    assert store.get_user(victim["id"])["is_member"] == 0


def test_public_user_exposes_member_and_access(client, store):
    store.create_user("adm2@example.invalid", GOOD, "A", role="admin", status="active")
    u = store.create_user("u2@example.invalid", GOOD, "U", status="active")
    client.post("/api/auth/login", json={"email": "adm2@example.invalid", "password": GOOD})
    rows = client.get("/api/admin/users").get_json()["users"]
    row = next(r for r in rows if r["id"] == u["uid"])
    assert row["is_member"] is False
    assert row["adult_access"] is False
