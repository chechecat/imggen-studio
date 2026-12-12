"""新用户验证邮箱后直接开通账号并一次性赠送 10 积分。"""
from flask import Flask
import pytest

import account_mail
import user_system as us

GOOD = "Field-Note-7q4v"


@pytest.fixture
def store(tmp_path):
    s = us.UserStore(tmp_path / "app.db")
    s.init_db()
    return s


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setenv("ACCOUNT_EMAIL_ENABLED", "1")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_dummy")
    monkeypatch.setenv("ACCOUNT_EMAIL_BASE_URL", "https://artcat.uk")
    monkeypatch.setattr(account_mail, "dispatch", lambda *a, **kw: True)
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    app.register_blueprint(us.create_admin_blueprint(store))
    return app.test_client()


def test_open_register_is_pending_with_zero_credits_then_verify_activates_and_grants_10(client, store):
    r = client.post("/api/auth/register", json={
        "email": "fresh@example.invalid",
        "password": GOOD,
        "display_name": "Fresh",
    })
    assert r.status_code == 201
    body = r.get_json()
    assert body["user"]["status"] == "pending"
    assert body["user"]["credits"] == 0
    assert body["user"]["email_verified"] is False
    assert body.get("verification_email_sent") is True

    # 登录并在确认邮件前检查权限/积分仍为 0
    lr = client.post("/api/auth/login", json={"email": "fresh@example.invalid", "password": GOOD})
    assert lr.status_code == 200
    csrf = lr.get_json()["csrf"]
    user = store.get_user_by_email("fresh@example.invalid")
    assert user["credits"] == 0

    # 打开验证链接确认邮箱
    tok = store.issue_email_token("verify", user["email"], user["id"])
    vr = client.post("/api/auth/verify-email/confirm",
                     json={"token": tok},
                     headers={"X-CSRF-Token": csrf})
    assert vr.status_code == 200
    vbody = vr.get_json()
    assert vbody["ok"] is True
    assert vbody["activated"] is True
    assert vbody["credits_added"] == 10
    assert vbody["user"]["status"] == "active"
    assert vbody["user"]["credits"] == 10
    assert vbody["user"]["email_verified"] is True

    fresh = store.get_user(user["id"])
    assert fresh["status"] == "active"
    assert fresh["approved_at"]
    assert fresh["credits"] == 10

    # 再发一次验证 token 也绝不能重复领 10 积分
    tok2 = store.issue_email_token("verify", user["email"], user["id"])
    vr2 = client.post("/api/auth/verify-email/confirm",
                      json={"token": tok2},
                      headers={"X-CSRF-Token": csrf})
    assert vr2.status_code == 200
    assert vr2.get_json()["credits_added"] == 0
    assert store.get_user(user["id"])["credits"] == 10

    with store.connect() as con:
        rows = con.execute(
            "SELECT delta, reason FROM credit_ledger WHERE user_id=? ORDER BY id",
            (user["id"],),
        ).fetchall()
    assert [(r["delta"], r["reason"]) for r in rows] == [(10, "email_verify_bonus")]


def test_email_first_registration_token_activates_and_grants_10(client, store):
    reg_tok = store.issue_email_token("register", "pre@example.invalid")
    r = client.post("/api/auth/register", json={
        "email": "pre@example.invalid",
        "password": GOOD,
        "display_name": "Pre",
        "registration_token": reg_tok,
    })
    assert r.status_code == 201
    user_json = r.get_json()["user"]
    assert user_json["status"] == "active"
    assert user_json["email_verified"] is True
    assert user_json["credits"] == 10

    u = store.get_user_by_email("pre@example.invalid")
    assert u["approved_at"]
    with store.connect() as con:
        rows = con.execute(
            "SELECT delta, reason FROM credit_ledger WHERE user_id=? ORDER BY id",
            (u["id"],),
        ).fetchall()
    assert [(r["delta"], r["reason"]) for r in rows] == [(10, "email_verify_bonus")]


def test_email_first_registration_with_invite_stacks_welcome_and_invite_bonus(client, store):
    code = store.create_invite(created_by=1, credits_bonus=25)
    reg_tok = store.issue_email_token("register", "combo@example.invalid")
    r = client.post("/api/auth/register", json={
        "email": "combo@example.invalid",
        "password": GOOD,
        "display_name": "Combo",
        "invite_code": code,
        "registration_token": reg_tok,
    })
    assert r.status_code == 201
    u_json = r.get_json()["user"]
    assert u_json["status"] == "active"
    assert u_json["credits"] == 35


def test_admin_approve_does_not_grant_welcome_credits_without_email_verify(client, store):
    store.create_user("adm@example.invalid", GOOD, "Adm", role="admin", status="active")
    adm_csrf = client.post("/api/auth/login", json={"email": "adm@example.invalid", "password": GOOD}).get_json()["csrf"]
    u = store.create_user("wait@example.invalid", GOOD, "Wait", status="pending")

    ar = client.post(f"/api/admin/users/{u['uid']}/approve", headers={"X-CSRF-Token": adm_csrf})
    assert ar.status_code == 200
    after_approve = store.get_user(u["id"])
    assert after_approve["status"] == "active"
    assert after_approve["credits"] == 0

    # 该用户后续自己验证邮箱时，仍可领取一次 10 积分
    client.post("/api/auth/logout")
    u_csrf = client.post("/api/auth/login", json={"email": "wait@example.invalid", "password": GOOD}).get_json()["csrf"]
    tok = store.issue_email_token("verify", u["email"], u["id"])
    vr = client.post("/api/auth/verify-email/confirm", json={"token": tok}, headers={"X-CSRF-Token": u_csrf})
    assert vr.status_code == 200
    assert vr.get_json()["activated"] is False
    assert vr.get_json()["credits_added"] == 10
    assert store.get_user(u["id"])["credits"] == 10


def test_blocked_and_wrong_user_verify_rejected(store):
    u1 = store.create_user("u1@example.invalid", GOOD, "U1", status="pending")
    u2 = store.create_user("u2@example.invalid", GOOD, "U2", status="pending")
    tok1 = store.issue_email_token("verify", u1["email"], u1["id"])
    assert store.confirm_account_email(tok1, u2["id"]) is None

    store.set_status(u1["id"], "blocked")
    assert store.confirm_account_email(tok1, u1["id"]) is None
    assert store.get_user(u1["id"])["credits"] == 0
