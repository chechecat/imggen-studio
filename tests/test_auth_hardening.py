"""登录防刷与设备管理。

三件事必须守住：
1. 限流键必须是真实访客 IP —— 用 Cloudflare 边缘节点 IP 会把同一地区的人
   关进同一个桶，既误伤又拦不住分布式撞库；
2. 账号维度要有递增锁定 —— 只按 IP 限流，换个出口就能接着撞；
3. 会话只能删自己的。
"""
import pytest
from flask import Flask

import user_system as us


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


def _login(client, email, password, headers=None):
    return client.post("/api/auth/login", json={"email": email, "password": password},
                       headers=headers or {})


def _csrf(client):
    return client.get("/api/auth/me").get_json()["csrf"]


# ---------- 真实 IP ----------

def test_client_ip_prefers_cloudflare_header():
    app = Flask(__name__)
    with app.test_request_context("/", headers={
        "CF-Connecting-IP": "203.0.113.7",
        "X-Forwarded-For": "104.23.251.36",
    }, environ_base={"REMOTE_ADDR": "104.23.251.36"}):
        assert us.client_ip() == "203.0.113.7"


def test_client_ip_falls_back_to_remote_addr():
    app = Flask(__name__)
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "198.51.100.9"}):
        assert us.client_ip() == "198.51.100.9"


def test_login_rate_limit_keyed_by_real_ip(client, store):
    """不同地区的两个用户各自一个桶：一个人撞库不该把另一个人挤到 429。"""
    store.create_user("a@example.invalid", "Field-Note-7q4v", "A", status="active")
    store.create_user("b@example.invalid", "Field-Note-7q4v", "B", status="active")
    for _ in range(10):
        _login(client, "a@example.invalid", "wrongpass", {"CF-Connecting-IP": "203.0.113.1"})
    # 同一 IP 已经打满
    assert _login(client, "a@example.invalid", "wrongpass",
                  {"CF-Connecting-IP": "203.0.113.1"}).status_code == 429
    # 另一个 IP 的用户照常能登
    assert _login(client, "b@example.invalid", "Field-Note-7q4v",
                  {"CF-Connecting-IP": "203.0.113.2"}).status_code == 200


# ---------- 账号锁定 ----------

def test_backoff_is_incremental_and_capped(store):
    key = "login:email:x@example.invalid"
    locks = [store.throttle_fail(key) for _ in range(6)]
    assert locks[:4] == [0, 0, 0, 0]           # 前 4 次只计数
    assert locks[4] == 60                       # 第 5 次锁 1 分钟
    assert locks[5] == 120                      # 第 6 次翻倍
    last = 0
    for _ in range(20):
        last = store.throttle_fail(key)
    assert last == us.THROTTLE_MAX_LOCK          # 不会锁到天荒地老


def test_lockout_blocks_correct_password_too(client, store):
    """锁定期内即使密码对了也不放行 —— 否则锁定等于没有。"""
    store.create_user("lock@example.invalid", "Field-Note-7q4v", "L", status="active")
    for _ in range(5):
        _login(client, "lock@example.invalid", "wrongpass")
    r = _login(client, "lock@example.invalid", "Field-Note-7q4v")
    assert r.status_code == 429
    assert "分钟" in r.get_json()["error"]


def test_successful_login_clears_counter(client, store):
    key = "login:email:ok@example.invalid"
    store.create_user("ok@example.invalid", "Field-Note-7q4v", "O", status="active")
    for _ in range(3):
        _login(client, "ok@example.invalid", "wrongpass")
    assert store.throttle_remaining(key) == 0
    assert _login(client, "ok@example.invalid", "Field-Note-7q4v").status_code == 200
    # 计数被清掉：重新有 4 次免费额度
    assert store.throttle_fail(key) == 0


def test_lockout_is_per_account_not_global(client, store):
    store.create_user("victim@example.invalid", "Field-Note-7q4v", "V", status="active")
    store.create_user("other@example.invalid", "Field-Note-7q4v", "B", status="active")
    for _ in range(5):
        _login(client, "victim@example.invalid", "wrongpass")
    assert _login(client, "victim@example.invalid", "Field-Note-7q4v").status_code == 429
    assert _login(client, "other@example.invalid", "Field-Note-7q4v").status_code == 200


def test_stale_counter_decays(store):
    """锁了人 6 小时不管，下次再来不该还接着锁。"""
    key = "login:email:old@example.invalid"
    for _ in range(5):
        store.throttle_fail(key)
    con = store.connect()
    con.execute("UPDATE auth_throttle SET last_at=? WHERE key=?", (0, key))
    con.commit()
    con.close()
    assert store.throttle_remaining(key) == 0
    assert store.throttle_fail(key) == 0


# ---------- 登录设备 ----------

def test_sessions_list_marks_current(client, store):
    user = store.create_user("s@example.invalid", "Field-Note-7q4v", "S", status="active")
    store.create_session(user["id"], "203.0.113.5", "device-A")
    store.create_session(user["id"], "203.0.113.6", "device-B")
    _login(client, "s@example.invalid", "Field-Note-7q4v")
    rows = client.get("/api/auth/sessions").get_json()["sessions"]
    assert len(rows) == 3
    assert sum(1 for r in rows if r["current"]) == 1
    assert {r["ip"] for r in rows} == {"203.0.113.5", "203.0.113.6", "127.0.0.1"}
    assert all("token_hash" not in r for r in rows)


def test_revoke_other_sessions_keeps_current(client, store):
    user = store.create_user("r@example.invalid", "Field-Note-7q4v", "R", status="active")
    store.create_session(user["id"], "203.0.113.5", "device-A")
    store.create_session(user["id"], "203.0.113.6", "device-B")
    _login(client, "r@example.invalid", "Field-Note-7q4v")
    csrf = _csrf(client)
    r = client.post("/api/auth/sessions/revoke-others", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.get_json()["removed"] == 2
    rows = client.get("/api/auth/sessions").get_json()["sessions"]
    assert len(rows) == 1 and rows[0]["current"]


def test_cannot_revoke_someone_elses_session(client, store):
    victim = store.create_user("v@example.invalid", "Field-Note-7q4v", "V", status="active")
    store.create_session(victim["id"], "203.0.113.9", "victim-device")
    store.create_user("attacker@example.invalid", "Field-Note-7q4v", "A", status="active")
    _login(client, "attacker@example.invalid", "Field-Note-7q4v")
    csrf = _csrf(client)
    victim_session_id = store.list_sessions(victim["id"])[0]["id"]
    r = client.post("/api/auth/sessions/revoke", json={"id": victim_session_id},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.get_json()["removed"] is False          # 没删掉
    assert len(store.list_sessions(victim["id"])) == 1


def test_sessions_require_login(client):
    assert client.get("/api/auth/sessions").status_code == 401


# ---------- Turnstile ----------

def test_turnstile_disabled_when_no_keys(monkeypatch):
    monkeypatch.delenv("TURNSTILE_SITE_KEY", raising=False)
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    assert us.turnstile_enabled() is False
    assert us.turnstile_verify("") is True            # 未配置 → 放行，不影响现网


def test_turnstile_blocks_register_without_token(client, store, monkeypatch):
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "site-key")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secret-key")
    r = client.post("/api/auth/register", json={
        "email": "new@example.invalid", "password": "Field-Note-7q4v"})
    assert r.status_code == 400
    assert "人机验证" in r.get_json()["error"]
    assert store.get_user_by_email("new@example.invalid") is None


def test_turnstile_failure_fails_closed(monkeypatch):
    """验证服务连不上时必须拒绝，不能静默放行。"""
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "site-key")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secret-key")

    def boom(*args, **kwargs):
        raise OSError("network down")

    monkeypatch.setattr(us.urllib.request, "urlopen", boom)
    assert us.turnstile_verify("any-token") is False


def test_public_config_hides_key_when_disabled(client, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "site-key")
    assert client.get("/api/auth/public-config").get_json()["turnstile_site_key"] == ""
