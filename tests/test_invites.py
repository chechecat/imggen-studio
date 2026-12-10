"""邀请码：自带额度 + 登录后自助激活。

要守住的几条（都来自实际需求）：

1. 邀请码能带积分，且不同码额度可以不同；
2. 积分走账本（credit_ledger），不是偷偷改字段 —— 后台要能查到来源；
3. GitHub 登录建的 pending 号，输入邀请码后立刻变 active；
4. 同一个码用满次数就不能再用；过期也不能用；
5. 已 active 的用户再用码，拿积分但不重复改激活时间；
6. 注册时填邀请码，额度同样到账（不能只有一个入口生效）。
"""
import uuid

import pytest
from flask import Flask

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


def login(client, store, email, password=GOOD):
    client.post("/api/auth/login", json={"email": email, "password": password})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    return me


# ---------- 表结构与基本行为 ----------

def test_invite_carries_credit_bonus(store):
    # 一码一用：传 uses_left=2 也会被压成 1
    code = store.create_invite(created_by=1, uses_left=2, credits_bonus=500)
    rows = store.list_invites()
    row = next(r for r in rows if r["code"] == code)
    assert row["credits_bonus"] == 500
    assert row["uses_left"] == 1, "一码一用，落地恒为 1"


def test_different_invites_can_have_different_bonus(store):
    a = store.create_invite(1, credits_bonus=100)
    b = store.create_invite(1, credits_bonus=800)
    by_code = {r["code"]: r["credits_bonus"] for r in store.list_invites()}
    assert by_code[a] == 100
    assert by_code[b] == 800


def test_consume_returns_bonus_and_decrements(store):
    code = store.create_invite(1, uses_left=1, credits_bonus=250)
    got = store.consume_invite(code)
    assert got is not None
    assert got["credits_bonus"] == 250
    # 用完就不能再用
    assert store.consume_invite(code) is None


def test_consume_rejects_expired(store):
    code = store.create_invite(1, expires_at="2000-01-01T00:00:00+00:00")
    assert store.consume_invite(code) is None


def test_consume_rejects_unknown(store):
    assert store.consume_invite("no-such-code") is None
    assert store.consume_invite("") is None


# ---------- 自助激活 ----------

def test_pending_user_becomes_active_and_gets_credits(store):
    u = store.create_user("g@example.invalid", GOOD, "G", status="pending")
    assert u["status"] == "pending"
    code = store.create_invite(1, credits_bonus=400)
    got = store.redeem_invite(u["id"], code)
    assert got and got["credits_bonus"] == 400
    fresh = store.get_user(u["id"])
    assert fresh["status"] == "active"
    assert fresh["credits"] == 400
    assert fresh["approved_at"], "激活要留时间戳"
    # 账本要能看到来源
    with store.connect() as con:
        rows = con.execute(
            "SELECT delta, reason FROM credit_ledger WHERE user_id=? ORDER BY id",
            (u["id"],)).fetchall()
    assert [(r["delta"], r["reason"]) for r in rows] == [(400, "invite_redeem")]


def test_active_user_keeps_status_and_stacks_credits(store):
    u = store.create_user("a@example.invalid", GOOD, "A", status="active")
    before = store.get_user(u["id"])
    code = store.create_invite(1, credits_bonus=300)
    store.redeem_invite(u["id"], code)
    after = store.get_user(u["id"])
    assert after["status"] == "active"
    assert after["credits"] == 300
    # 不该被重新写 approved_at
    assert after["approved_at"] == before["approved_at"]


def test_redeem_with_zero_bonus_still_activates(store):
    u = store.create_user("z@example.invalid", GOOD, "Z", status="pending")
    code = store.create_invite(1, credits_bonus=0)
    got = store.redeem_invite(u["id"], code)
    assert got["credits_bonus"] == 0
    fresh = store.get_user(u["id"])
    assert fresh["status"] == "active"
    assert fresh["credits"] == 0


def test_redeem_invalid_code_changes_nothing(store):
    u = store.create_user("n@example.invalid", GOOD, "N", status="pending")
    assert store.redeem_invite(u["id"], "bogus") is None
    fresh = store.get_user(u["id"])
    assert fresh["status"] == "pending"
    assert fresh["credits"] == 0


def test_redeem_does_not_burn_code_when_user_missing(store):
    """用户不存在时必须先报错，不能把码白白扣掉。"""
    code = store.create_invite(1, credits_bonus=100)
    assert store.redeem_invite(999999, code) is None
    row = next((r for r in store.list_invites() if r["code"] == code), None)
    assert row is not None, "码不能被删除"
    assert row["uses_left"] == 1, "用户不存在时不能消耗邀请码"


# ---------- HTTP 端点 ----------

def test_endpoint_activates_github_style_pending_user(client, store):
    email = f"gh-{uuid.uuid4().hex[:8]}@example.invalid"
    u = store.create_user(email, GOOD, "GH", status="pending")
    code = store.create_invite(1, credits_bonus=600)
    me = login(client, store, email)
    r = client.post("/api/auth/redeem-invite", json={"code": code},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    body = r.get_json()
    assert body["credits_added"] == 600
    assert body["user"]["status"] == "active"
    assert body["user"]["credits"] == 600


def test_endpoint_rejects_bad_code(client, store):
    email = f"bad-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "B", status="pending")
    me = login(client, store, email)
    r = client.post("/api/auth/redeem-invite", json={"code": "nope-nope"},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "无效" in r.get_json()["error"]


def test_endpoint_requires_login(client, store):
    code = store.create_invite(1, credits_bonus=100)
    r = client.post("/api/auth/redeem-invite", json={"code": code})
    assert r.status_code == 401


def test_endpoint_requires_csrf(client, store):
    email = f"csrf-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "C", status="pending")
    login(client, store, email)
    code = store.create_invite(1, credits_bonus=100)
    r = client.post("/api/auth/redeem-invite", json={"code": code})
    assert r.status_code == 403


def test_endpoint_rejects_empty_code(client, store):
    email = f"e-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "E", status="pending")
    me = login(client, store, email)
    r = client.post("/api/auth/redeem-invite", json={"code": "  "},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400


# ---------- 注册路径也要到账 ----------

def test_register_with_invite_grants_bonus(client, store):
    code = store.create_invite(1, uses_left=1, credits_bonus=350)
    email = f"reg-{uuid.uuid4().hex[:8]}@example.invalid"
    r = client.post("/api/auth/register", json={
        "email": email, "password": GOOD, "display_name": "R",
        "invite_code": code,
    })
    assert r.status_code == 201
    body = r.get_json()
    assert body["user"]["status"] == "active"
    assert body["user"]["credits"] == 350
    u = store.get_user_by_email(email)
    with store.connect() as con:
        reason = con.execute(
            "SELECT reason FROM credit_ledger WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (u["id"],)).fetchone()["reason"]
    assert reason == "invite_register"


def test_register_without_invite_stays_pending_and_has_no_credits(client, store):
    email = f"noinv-{uuid.uuid4().hex[:8]}@example.invalid"
    r = client.post("/api/auth/register", json={
        "email": email, "password": GOOD, "display_name": "N",
    })
    assert r.status_code == 201
    body = r.get_json()
    assert body["user"]["status"] == "pending"
    assert body["user"]["credits"] == 0


# ---------- 管理员生成时带额度 ----------

def test_admin_creates_invite_with_bonus(client, store):
    store.create_user("adm@example.invalid", GOOD, "A", role="admin", status="active")
    me = login(client, store, "adm@example.invalid")
    r = client.post("/api/admin/invites", json={"uses_left": 3, "credits_bonus": 750},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 201
    body = r.get_json()
    assert body["credits_bonus"] == 750
    row = next(x for x in store.list_invites() if x["code"] == body["code"])
    assert row["credits_bonus"] == 750
    # 一码一用：即使请求里写 3 次，也只能是 1
    assert row["uses_left"] == 1


def test_admin_invite_bonus_is_clamped(client, store):
    store.create_user("adm2@example.invalid", GOOD, "A", role="admin", status="active")
    me = login(client, store, "adm2@example.invalid")
    r = client.post("/api/admin/invites", json={"credits_bonus": -50},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 201
    assert r.get_json()["credits_bonus"] == 0


# ---------- 改老邀请码的额度 ----------

def test_existing_invite_bonus_can_be_raised(store):
    """后天加的功能：老码原本额度是 0，要能就地改。"""
    code = store.create_invite(1, credits_bonus=0)
    assert store.get_invite(code)["credits_bonus"] == 0
    store.set_invite_bonus(code, 500)
    assert store.get_invite(code)["credits_bonus"] == 500
    # 改完立即对兑换生效
    u = store.create_user("ra@example.invalid", GOOD, "R", status="pending")
    got = store.redeem_invite(u["id"], code)
    assert got["credits_bonus"] == 500
    assert store.get_user(u["id"])["credits"] == 500


def test_update_endpoint_accepts_bonus_and_uses(client, store):
    store.create_user("adm3@example.invalid", GOOD, "A", role="admin", status="active")
    me = login(client, store, "adm3@example.invalid")
    code = store.create_invite(1, uses_left=1, credits_bonus=0)
    r = client.post(f"/api/admin/invites/{code}/update",
                    json={"credits_bonus": 800, "uses_left": 5},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200
    row = store.get_invite(code)
    assert row["credits_bonus"] == 800
    # 次数只有 0/1 两态，5 被压成 1
    assert row["uses_left"] == 1


def test_update_endpoint_404_for_unknown_code(client, store):
    store.create_user("adm4@example.invalid", GOOD, "A", role="admin", status="active")
    me = login(client, store, "adm4@example.invalid")
    r = client.post("/api/admin/invites/nope/update", json={"credits_bonus": 100},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 404


def test_update_endpoint_rejects_empty_payload(client, store):
    store.create_user("adm5@example.invalid", GOOD, "A", role="admin", status="active")
    me = login(client, store, "adm5@example.invalid")
    code = store.create_invite(1, credits_bonus=0)
    r = client.post(f"/api/admin/invites/{code}/update", json={},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400


def test_update_requires_admin(client, store):
    email = f"nonadm-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "N", status="active")
    me = login(client, store, email)
    code = store.create_invite(1, credits_bonus=0)
    r = client.post(f"/api/admin/invites/{code}/update", json={"credits_bonus": 999},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 403
    assert store.get_invite(code)["credits_bonus"] == 0
