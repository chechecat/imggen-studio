"""密码强度规则。

要点：
1. 弱密码必须被拒（长度、常见密码、纯数字、重复字符、含邮箱）；
2. 老密码不在登录时被检查 —— 否则现有 8 位密码的用户会被锁在门外；
3. 前端和后端用同一套规则，避免「前端过了后端拒」。
"""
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


# ---------- 规则本身 ----------

def test_good_password_passes():
    assert us.password_problem(GOOD) == ""


def test_too_short_rejected():
    assert "至少" in us.password_problem("Ab3-x9")


def test_common_passwords_rejected():
    for pwd in ("password123", "1234567890", "qwertyuiop", "woaini1314",
                "qq123456789", "admin12345", "password1234"):
        assert us.password_problem(pwd), pwd


def test_all_digits_rejected():
    assert "全是数字" in us.password_problem("9471293846")


def test_repeated_chars_rejected():
    assert us.password_problem("aaaaaaaaaaaa")


def test_password_containing_email_rejected():
    assert "邮箱" in us.password_problem("linqiyuan2016-pass", "linqiyuan2016@gmail.com")
    assert "邮箱" in us.password_problem("MyVictim99x", "", "victim")


def test_short_email_prefix_does_not_over_reject():
    """邮箱本地部分只有 1~3 位时不该比，否则 a@x.com 的用户几乎无法设密码。"""
    assert us.password_problem("Field-Note-7q4v", "a@x.com") == ""
    assert us.password_problem("Field-Note-7q4v", "ab@x.com") == ""


def test_case_insensitive_common_password():
    assert us.password_problem("PassWord123")


def test_very_long_password_rejected():
    assert "最多" in us.password_problem("Aa1-" * 40)


# ---------- 注册接口 ----------

def test_register_rejects_weak_password(client, store, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    r = client.post("/api/auth/register", json={
        "email": "weak@example.invalid", "password": "password123"})
    assert r.status_code == 400
    assert "常见" in r.get_json()["error"]
    assert store.get_user_by_email("weak@example.invalid") is None


def test_register_accepts_strong_password(client, store, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    r = client.post("/api/auth/register", json={
        "email": "strong@example.invalid", "password": GOOD})
    assert r.status_code == 201


def test_register_error_message_is_specific(client, monkeypatch):
    """不能只说「邮箱或密码不合法」—— 用户不知道要改什么。"""
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    r = client.post("/api/auth/register", json={
        "email": "short@example.invalid", "password": "Ab3-x9"})
    assert "至少 10 位" in r.get_json()["error"]


# ---------- 老用户不被误伤 ----------

def test_login_still_works_for_short_legacy_password(client, store):
    """关键：规则只作用于设置密码，不回溯检查已有账号。"""
    user = store.create_user("legacy@example.invalid", GOOD, "L", status="active")
    con = store.connect()
    from werkzeug.security import generate_password_hash
    con.execute("UPDATE users SET password_hash=? WHERE id=?",
                (generate_password_hash("short7x"), user["id"]))
    con.commit()
    con.close()
    r = client.post("/api/auth/login",
                    json={"email": "legacy@example.invalid", "password": "short7x"})
    assert r.status_code == 200


# ---------- 改密码 / 管理员重置 ----------

def test_change_password_rejects_weak(client, store, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    store.create_user("cp@example.invalid", GOOD, "C", status="active")
    client.post("/api/auth/login", json={"email": "cp@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post("/api/auth/change-password",
                    json={"old_password": GOOD, "new_password": "9471293846"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400
    assert "全是数字" in r.get_json()["error"]


def test_change_password_accepts_strong(client, store, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    store.create_user("cp2@example.invalid", GOOD, "C", status="active")
    client.post("/api/auth/login", json={"email": "cp2@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post("/api/auth/change-password",
                    json={"old_password": GOOD, "new_password": "Quartz-Mint-3b8z"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200


def test_admin_reset_rejects_weak(client, store):
    store.create_user("adm@example.invalid", GOOD, "A", role="admin", status="active")
    u = store.create_user("tgt@example.invalid", GOOD, "T", status="active")
    client.post("/api/auth/login", json={"email": "adm@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post(f"/api/admin/users/{u['uid']}/reset-password",
                    json={"password": "password123"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400


def test_set_password_raises_on_weak(store):
    u = store.create_user("sp@example.invalid", GOOD, "S", status="active")
    with pytest.raises(ValueError):
        store.set_password(u["id"], "password123")
