"""会话上限、管理员强制下线、安全响应头。

这三项的共同点：都是「出事之后才后悔」的防护。
1. 会话无上限 → cookie 泄露后旧会话永远有效（实测管理员积到 52 个）；
2. 管理员不能踢人 → 只能封禁，而封禁会连带禁止登录，太重；
3. 无安全响应头 → 可被 iframe 嵌套（点击劫持），首次访问可能被降级。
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


# ---------- 会话上限 ----------

def test_sessions_capped_and_oldest_dropped(store):
    user = store.create_user("cap@example.invalid", GOOD, "C", status="active")
    tokens = []
    for i in range(us.MAX_SESSIONS_PER_USER + 5):
        token, _ = store.create_session(user["id"], f"10.0.0.{i}", f"dev-{i}")
        tokens.append(token)
    rows = store.list_sessions(user["id"])
    assert len(rows) == us.MAX_SESSIONS_PER_USER
    # 最新的必须还在，最旧的必须被踢
    assert store.session_id_for_token(tokens[-1]) is not None
    assert store.session_id_for_token(tokens[0]) is None


def test_cap_is_per_user_not_global(store):
    a = store.create_user("a@example.invalid", GOOD, "A", status="active")
    b = store.create_user("b@example.invalid", GOOD, "B", status="active")
    for _ in range(us.MAX_SESSIONS_PER_USER):
        store.create_session(a["id"])
    store.create_session(b["id"])
    assert len(store.list_sessions(a["id"])) == us.MAX_SESSIONS_PER_USER
    assert len(store.list_sessions(b["id"])) == 1


def test_expired_sessions_are_purged_on_create(store):
    user = store.create_user("exp@example.invalid", GOOD, "E", status="active")
    store.create_session(user["id"])
    con = store.connect()
    con.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00' WHERE user_id=?",
                (user["id"],))
    con.commit()
    con.close()
    store.create_session(user["id"])
    con = store.connect()
    rows = con.execute("SELECT expires_at FROM sessions WHERE user_id=?",
                       (user["id"],)).fetchall()
    con.close()
    assert all(r["expires_at"] > "2000-01-01T00:00:00" for r in rows)


# ---------- 管理员强制下线 ----------

def test_admin_force_logout_kills_all_sessions(client, store):
    store.create_user("adm@example.invalid", GOOD, "A", role="admin", status="active")
    victim = store.create_user("vic@example.invalid", GOOD, "V", status="active")
    for _ in range(3):
        store.create_session(victim["id"], "203.0.113.7", "old-device")
    client.post("/api/auth/login", json={"email": "adm@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]

    r = client.post(f"/api/admin/users/{victim['uid']}/force-logout",
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.get_json()["removed"] == 3
    assert store.list_sessions(victim["id"]) == []
    # 账号本身没被封，仍可重新登录
    assert store.get_user(victim["id"])["status"] == "active"


def test_force_logout_requires_admin(client, store):
    store.create_user("u@example.invalid", GOOD, "U", status="active")
    other = store.create_user("o@example.invalid", GOOD, "O", status="active")
    client.post("/api/auth/login", json={"email": "u@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post(f"/api/admin/users/{other['uid']}/force-logout",
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403


def test_force_logout_requires_csrf(client, store):
    store.create_user("adm2@example.invalid", GOOD, "A", role="admin", status="active")
    v = store.create_user("v2@example.invalid", GOOD, "V", status="active")
    store.create_session(v["id"])
    client.post("/api/auth/login", json={"email": "adm2@example.invalid", "password": GOOD})
    r = client.post(f"/api/admin/users/{v['uid']}/force-logout")
    assert r.status_code == 403
    assert len(store.list_sessions(v["id"])) == 1


def test_admin_can_inspect_other_user_sessions(client, store):
    store.create_user("adm3@example.invalid", GOOD, "A", role="admin", status="active")
    v = store.create_user("v3@example.invalid", GOOD, "V", status="active")
    store.create_session(v["id"], "203.0.113.9", "their-device")
    client.post("/api/auth/login", json={"email": "adm3@example.invalid", "password": GOOD})
    data = client.get(f"/api/admin/users/{v['uid']}/sessions").get_json()
    rows = data["sessions"]
    assert len(rows) == 1
    assert rows[0]["ip"] == "203.0.113.9"
    assert "token_hash" not in rows[0]
    assert rows[0]["current"] is False


def test_force_logout_unknown_user_404(client, store):
    store.create_user("adm4@example.invalid", GOOD, "A", role="admin", status="active")
    client.post("/api/auth/login", json={"email": "adm4@example.invalid", "password": GOOD})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    r = client.post("/api/admin/users/zzzzzz/force-logout",
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 404
