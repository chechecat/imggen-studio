"""会员申请：用户点「申请开通会员」→ 管理员收到待办 → 审批后开通。

为什么要有这个：之前非会员点权益只弹一句「请联系管理员」，
用户没有可操作的入口，管理员也不知道谁想要开通。

要守住的几条：
1. 申请是幂等的：重复点不会堆出多条待审；
2. 已是会员/管理员不能申请（没有意义，也不该产生噪音）；
3. 管理员审批后立刻变成会员，且只能处理 pending（防重复开通）；
4. 拒绝不改会员状态；
5. /api/auth/me 要带状态，前端据此显示按钮或「已发送」。
"""
import uuid

import pytest
from flask import Flask

import user_system as us

PW = "Field-Note-7q4v"


@pytest.fixture
def store(tmp_path):
    s = us.UserStore(tmp_path / "app.db")
    s.init_db()
    return s


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(us, "_ATTEMPTS", {})
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    app.register_blueprint(us.create_admin_blueprint(store))
    return app.test_client()


def login(client, email, password=PW):
    client.post("/api/auth/login", json={"email": email, "password": password})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    return me


# ---------- 数据层 ----------

def test_request_is_idempotent(store):
    u = store.create_user("u@example.invalid", PW, "U", status="active")
    a = store.request_membership(u["id"], "想开通")
    b = store.request_membership(u["id"], "再点一次")
    assert a["id"] == b["id"], "重复申请应该复用同一条待审"
    rows = store.list_membership_requests("pending")
    assert len(rows) == 1


def test_request_state_transitions(store):
    u = store.create_user("u2@example.invalid", PW, "U", status="active")
    assert store.member_request_state(u["id"], False)["status"] == "none"
    store.request_membership(u["id"])
    st = store.member_request_state(u["id"], False)
    assert st["status"] == "pending"
    assert st["can_request"] is False
    # 已是会员则直接 member
    assert store.member_request_state(u["id"], True)["status"] == "member"


def test_resolve_approve_grants_membership(store):
    u = store.create_user("u3@example.invalid", PW, "U", status="active")
    adm = store.create_user("a@example.invalid", PW, "A", role="admin", status="active")
    req = store.request_membership(u["id"])
    got = store.resolve_membership_request(req["id"], True, adm["id"])
    assert got["status"] == "approved"
    assert store.get_user(u["id"])["is_member"] == 1


def test_resolve_reject_keeps_non_member(store):
    u = store.create_user("u4@example.invalid", PW, "U", status="active")
    adm = store.create_user("a2@example.invalid", PW, "A", role="admin", status="active")
    req = store.request_membership(u["id"])
    got = store.resolve_membership_request(req["id"], False, adm["id"])
    assert got["status"] == "rejected"
    assert store.get_user(u["id"])["is_member"] == 0


def test_resolve_twice_is_noop(store):
    """重复点审批不能重复处理。"""
    u = store.create_user("u5@example.invalid", PW, "U", status="active")
    adm = store.create_user("a3@example.invalid", PW, "A", role="admin", status="active")
    req = store.request_membership(u["id"])
    assert store.resolve_membership_request(req["id"], True, adm["id"]) is not None
    assert store.resolve_membership_request(req["id"], True, adm["id"]) is None


# ---------- HTTP ----------

def test_user_can_submit_request(client, store):
    email = f"req-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, PW, "R", status="active")
    me = login(client, email)
    r = client.post("/api/auth/member-request", json={}, headers={"X-CSRF-Token": me["csrf"]}
                    if False else {"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 201
    body = r.get_json()
    assert body["status"] == "pending"
    assert "等待管理员" in body["message"]


def test_duplicate_submit_returns_same_request(client, store):
    email = f"req2-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, PW, "R", status="active")
    me = login(client, email)
    h = {"X-CSRF-Token": me["csrf"]}
    r1 = client.post("/api/auth/member-request", json={}, headers=h)
    r2 = client.post("/api/auth/member-request", json={}, headers=h)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.get_json()["requested_at"] == r2.get_json()["requested_at"]
    assert len(store.list_membership_requests("pending")) == 1


def test_member_cannot_request(client, store):
    email = f"mem-{uuid.uuid4().hex[:8]}@example.invalid"
    u = store.create_user(email, PW, "M", status="active")
    store.set_member(u["id"], True)
    me = login(client, email)
    r = client.post("/api/auth/member-request", json={}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert r.get_json()["status"] == "member"


def test_request_requires_login(client):
    r = client.post("/api/auth/member-request", json={})
    assert r.status_code == 401


def test_me_reports_request_state(client, store):
    email = f"me-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, PW, "M", status="active")
    me = login(client, email)
    assert me["user"]["member_request"]["status"] == "none"
    client.post("/api/auth/member-request", json={}, headers={"X-CSRF-Token": me["csrf"]})
    again = client.get("/api/auth/me").get_json()
    assert again["user"]["member_request"]["status"] == "pending"


def test_admin_can_list_and_approve(client, store):
    adm_email = f"adm-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(adm_email, PW, "A", role="admin", status="active")
    user_email = f"tgt-{uuid.uuid4().hex[:8]}@example.invalid"
    u = store.create_user(user_email, PW, "T", status="active")
    store.request_membership(u["id"], "求开通")

    me = login(client, adm_email)
    h = {"X-CSRF-Token": me["csrf"]}
    rows = client.get("/api/admin/member-requests").get_json()["requests"]
    mine = [r for r in rows if r["user_id"] == u["id"]]
    assert mine, "管理员应能看到待审申请"
    assert mine[0]["user_email"] == user_email

    r = client.post(f"/api/admin/member-requests/{mine[0]['id']}/resolve",
                    json={"approve": True}, headers=h)
    assert r.status_code == 200
    assert store.get_user(u["id"])["is_member"] == 1


def test_non_admin_cannot_approve(client, store):
    email = f"plain-{uuid.uuid4().hex[:8]}@example.invalid"
    u = store.create_user(email, PW, "P", status="active")
    victim = store.create_user(f"v-{uuid.uuid4().hex[:8]}@example.invalid", PW, "V", status="active")
    req = store.request_membership(victim["id"])
    me = login(client, email)
    r = client.post(f"/api/admin/member-requests/{req['id']}/resolve",
                    json={"approve": True}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403
    assert store.get_user(victim["id"])["is_member"] == 0


def test_admin_list_validates_status(client, store):
    adm_email = f"adm2-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(adm_email, PW, "A", role="admin", status="active")
    login(client, adm_email)
    r = client.get("/api/admin/member-requests?status=bogus")
    assert r.status_code == 400


def test_resolve_unknown_request_404(client, store):
    adm_email = f"adm3-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(adm_email, PW, "A", role="admin", status="active")
    me = login(client, adm_email)
    r = client.post("/api/admin/member-requests/999999/resolve",
                    json={"approve": True}, headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 404
