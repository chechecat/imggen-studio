"""测试 ¥9.99 一次性会员开通、纯积分兑换码及下线人工会员申请。"""
from flask import Flask
import pytest

import app as studio_app
import nowpay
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


def test_paid_member_sync_and_manual_member_request_gone(client, store):
    u = store.create_user("buyer@example.invalid", GOOD, "Buyer", status="active")
    assert not u["is_member"]
    assert store.member_request_state(u["id"], bool(u["is_member"]))["status"] == "purchase_required"

    csrf = client.post("/api/auth/login", json={"email": u["email"], "password": GOOD}).get_json()["csrf"]
    gone = client.post("/api/auth/member-request", json={}, headers={"X-CSRF-Token": csrf})
    assert gone.status_code == 410

    store.set_paid_member(u["id"], True)
    updated = store.get_user(u["id"])
    assert bool(updated["paid_member"]) is True
    assert updated["is_member"] is True

    # 即使管理员取消 is_member=0，已购买 paid_member 仍保有会员资格
    store.set_member(u["id"], False)
    toggled = store.get_user(u["id"])
    assert bool(toggled["paid_member"]) is True
    assert toggled["is_member"] is True


def test_credit_only_invites_reject_zero_bonus_and_require_verified_email(client, store):
    admin = store.create_user("adm@example.invalid", GOOD, "Adm", role="admin", status="active")
    adm_csrf = client.post("/api/auth/login", json={"email": admin["email"], "password": GOOD}).get_json()["csrf"]
    zero_resp = client.post("/api/admin/invites", json={"credits_bonus": 0}, headers={"X-CSRF-Token": adm_csrf})
    assert zero_resp.status_code == 400
    client.post("/api/auth/logout")

    code = store.create_invite(created_by=admin["id"], credits_bonus=15)
    pending_user = store.create_user("pending@example.invalid", GOOD, "Pending", status="pending")
    with pytest.raises(us.InviteEmailVerificationRequired):
        store.redeem_invite(pending_user["id"], code)
    assert store.get_user(pending_user["id"])["status"] == "pending"

    # 验证邮箱激活并送 10 积分后，再兑换可额外叠加 15 积分 -> 共 25
    tok = store.issue_email_token("verify", pending_user["email"], pending_user["id"])
    verified_user, activated, credits_added = store.confirm_email_and_reward(tok, pending_user["id"])
    assert verified_user["status"] == "active"
    assert activated is True
    assert credits_added == 10

    redeemed = store.redeem_invite(pending_user["id"], code)
    assert redeemed["credits_bonus"] == 15
    assert store.get_user(pending_user["id"])["credits"] == 25


def test_nowpay_member_endpoint_unlocks_paid_member(tmp_path, monkeypatch):
    class StubMemberGateway:
        def member_catalog(self):
            return {"status": "ENABLED", "price": "9.99"}

        def member_consult(self, user_id):
            return {"decision": "ALLOW"}

    s = us.UserStore(tmp_path / "studio.db")
    s.init_db()
    u = s.create_user("vip@example.invalid", GOOD, "Vip", status="active")
    monkeypatch.setattr(studio_app, "USER_STORE", s)
    monkeypatch.setitem(studio_app.app.extensions, "user_store", s)
    monkeypatch.setattr(studio_app, "NOWPAY_MEMBER", StubMemberGateway())

    c = studio_app.app.test_client()
    tok, csrf = s.create_session(u["id"])
    c.set_cookie(us.SESSION_COOKIE, tok)
    unverified_resp = c.post("/api/nowpay/member", json={}, headers={"X-CSRF-Token": csrf})
    assert unverified_resp.status_code == 403
    assert unverified_resp.get_json()["code"] == "email_unverified"

    verify_tok = s.issue_email_token("verify", u["email"], u["id"])
    s.confirm_email_and_reward(verify_tok, u["id"])

    resp = c.post("/api/nowpay/member", json={}, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["decision"] == "ALLOW"
    assert body["is_member"] is True
    assert bool(s.get_user(u["id"])["paid_member"]) is True


def test_member_catalog_requires_one_time_999():
    gw = object.__new__(nowpay.NowPayClient)
    gw._call = lambda *_a, **_kw: {
        "billing_mode": "ONE_TIME",
        "capability_status": "ENABLED",
        "charging_options": [{"price": "9.99"}],
    }
    assert gw.member_catalog() == {"status": "ENABLED", "price": "9.99"}

    gw._call = lambda *_a, **_kw: {
        "billing_mode": "ONE_TIME",
        "capability_status": "ENABLED",
        "charging_options": [{"price": "19.99"}],
    }
    with pytest.raises(nowpay.NowPayError) as err:
        gw.member_catalog()
    assert err.value.code == "member_price_mismatch"
