"""一码一用：每个邀请码全局只能兑换一次，但多个码可以叠加。

需求（用户明确）：邀请码不能重复叠积分，一次一用，但可以用多个邀请码叠加。

要守住：
1. 生成时无论传什么 uses_left，落地恒为 1；
2. 同一个码第二次兑换必定失败（哪怕换个人来兑）；
3. 同一个人可以用两个不同的码，两个码的积分都到账（叠加）；
4. 兑换中途失败要把码退回 —— 一码一用之后，烧掉就是永久损失；
5. 停用/启用只有两态，塞 5 也会被压成 1。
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


# ---------- 生成：恒为 1 ----------

def test_create_invite_always_single_use(store):
    code = store.create_invite(1, uses_left=5, credits_bonus=100)
    row = store.get_invite(code)
    assert row["uses_left"] == 1, "无论传多少，落地只能是 1"


def test_api_ignores_uses_left(client, store):
    store.create_user("adm@example.invalid", PW, "A", role="admin", status="active")
    me = login(client, "adm@example.invalid")
    r = client.post("/api/admin/invites",
                    json={"uses_left": 99, "credits_bonus": 50},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 201
    body = r.get_json()
    assert body["uses_left"] == 1
    row = store.get_invite(body["code"])
    assert row["uses_left"] == 1


# ---------- 一个码只能兑一次 ----------

def test_second_redeem_fails_for_same_user(store):
    u = store.create_user("u@example.invalid", PW, "U", status="pending")
    code = store.create_invite(1, credits_bonus=200)
    assert store.redeem_invite(u["id"], code) is not None
    assert store.redeem_invite(u["id"], code) is None, "同一个码不能兑第二次"
    assert store.get_user(u["id"])["credits"] == 200, "只能到账一次"


def test_second_redeem_fails_even_for_another_user(store):
    a = store.create_user("a@example.invalid", PW, "A", status="pending")
    b = store.create_user("b@example.invalid", PW, "B", status="pending")
    code = store.create_invite(1, credits_bonus=200)
    assert store.redeem_invite(a["id"], code) is not None
    assert store.redeem_invite(b["id"], code) is None, "码已被 A 用掉，B 不能再用"
    assert store.get_user(b["id"])["credits"] == 0


# ---------- 多个码可以叠加 ----------

def test_two_different_codes_stack(store):
    u = store.create_user("u2@example.invalid", PW, "U", status="pending")
    c1 = store.create_invite(1, credits_bonus=100)
    c2 = store.create_invite(1, credits_bonus=300)
    assert store.redeem_invite(u["id"], c1) is not None
    assert store.redeem_invite(u["id"], c2) is not None
    fresh = store.get_user(u["id"])
    assert fresh["credits"] == 400, "两个码应该叠加"
    with store.connect() as con:
        reasons = [r["reason"] for r in con.execute(
            "SELECT reason FROM credit_ledger WHERE user_id=? ORDER BY id", (u["id"],))]
    assert reasons == ["invite_redeem", "invite_redeem"]


def test_three_codes_keep_stacking(store):
    u = store.create_user("u3@example.invalid", PW, "U", status="active")
    total = 0
    for bonus in (10, 20, 30):
        code = store.create_invite(1, credits_bonus=bonus)
        assert store.redeem_invite(u["id"], code) is not None
        total += bonus
    assert store.get_user(u["id"])["credits"] == total


# ---------- 失败要退码 ----------

def test_redeem_failure_releases_code(store, monkeypatch):
    """加积分抛错时，一次性的码必须退回，否则用户永久损失。"""
    u = store.create_user("u4@example.invalid", PW, "U", status="pending")
    code = store.create_invite(1, credits_bonus=500)

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "_ledger", boom)
    with pytest.raises(RuntimeError):
        store.redeem_invite(u["id"], code)

    row = store.get_invite(code)
    assert row is not None
    assert row["uses_left"] == 1, "失败后码要退回可用"


def test_success_consumes_code_permanently(store):
    u = store.create_user("u5@example.invalid", PW, "U", status="pending")
    code = store.create_invite(1, credits_bonus=100)
    store.redeem_invite(u["id"], code)
    assert store.get_invite(code)["uses_left"] == 0


# ---------- 停用/启用两态 ----------

def test_set_uses_is_binary(store):
    code = store.create_invite(1, credits_bonus=10)
    store.set_invite_uses(code, 5)
    assert store.get_invite(code)["uses_left"] == 1, "5 应被压成 1"
    store.set_invite_uses(code, 0)
    assert store.get_invite(code)["uses_left"] == 0
    store.set_invite_uses(code, 1)
    assert store.get_invite(code)["uses_left"] == 1


def test_disabled_code_cannot_be_used(store):
    u = store.create_user("u6@example.invalid", PW, "U", status="pending")
    code = store.create_invite(1, credits_bonus=100)
    store.set_invite_uses(code, 0)
    assert store.redeem_invite(u["id"], code) is None


# ---------- HTTP 全链路 ----------

def test_http_two_codes_stack(client, store):
    email = f"stack-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, PW, "S", status="pending")
    adm_email = f"adm2-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(adm_email, PW, "A", role="admin", status="active")

    # 注意：每次登录都会换新会话，CSRF 也跟着换。
    # 切账号后必须重新取 csrf，否则请求会被 403 拦掉（不是权限问题）。
    adm = login(client, adm_email)
    ah = {"X-CSRF-Token": adm["csrf"]}
    c1 = client.post("/api/admin/invites", json={"credits_bonus": 70},
                     headers=ah).get_json()["code"]
    c2 = client.post("/api/admin/invites", json={"credits_bonus": 30},
                     headers=ah).get_json()["code"]

    me = login(client, email)
    h = {"X-CSRF-Token": me["csrf"]}
    r1 = client.post("/api/auth/redeem-invite", json={"code": c1}, headers=h)
    assert r1.status_code == 200, r1.get_json()

    # 兑换会刷新会话内的东西吗？重取一次 csrf 更稳
    h = {"X-CSRF-Token": client.get("/api/auth/me").get_json()["csrf"]}
    r2 = client.post("/api/auth/redeem-invite", json={"code": c2}, headers=h)
    assert r2.status_code == 200, r2.get_json()
    assert r2.get_json()["user"]["credits"] == 100

    # 再用 c1 应该失败（已被用掉）
    h = {"X-CSRF-Token": client.get("/api/auth/me").get_json()["csrf"]}
    r3 = client.post("/api/auth/redeem-invite", json={"code": c1}, headers=h)
    assert r3.status_code == 400
    assert "无效" in r3.get_json()["error"]
