"""社交登录（GitHub / Google）。

要守住的几条：

1. **没配置就等于没开启** —— 不配 client_id/secret 时按钮不出现、端点也只回
   一个错误码，不会半开着。
2. **state 一次性且绑浏览器** —— 只存 DB 挡不住登录 CSRF（把发起人自己的
   callback 链接塞给受害者）；只存 cookie 挡不住重放。两道都要。
3. **邮箱必须是 provider 验证过的** —— 否则“邮箱相同就绑定”等于把账号送给
   任何能在自己社交账号里填你邮箱的人。
4. **没有密码的账号不能用密码登录** —— password_hash 是 NOT NULL，写的是
   哨兵值；必须挡在 check_password_hash 之前，否则它抛异常（500）而不是失败。
5. **同一个人重复登录不能建出第二个账号**。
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
    return app.test_client()


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "gh-cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "gh-secret")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "gg-cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gg-secret")
    monkeypatch.setenv("OAUTH_BASE_URL", "https://artcat.uk")
    return monkeypatch


def _state_from(client):
    # state cookie 绑在 /api/auth/oauth 路径上（callback 会带着它），
    # 所以取值时也必须指定 path，否则拿到的是空。
    cookie = client.get_cookie(us.OAUTH_STATE_COOKIE, path="/api/auth/oauth")
    assert cookie is not None, "start 必须下发 state cookie"
    return cookie.value


def _profile(subject="42", email="new@example.invalid", name="New"):
    return {"subject": subject, "email": email, "name": name}


# ---------- 哨兵密码 ----------

def test_no_password_account_cannot_login_with_password(store):
    user = store.create_oauth_user("oauth@example.invalid", "O", status="active")
    assert user["password_hash"] == us.OAUTH_NO_PASSWORD
    assert not us.has_usable_password(user["password_hash"])
    # 关键：不能抛异常，只能是“登录失败”
    assert store.authenticate("oauth@example.invalid", "anything-at-all") is None
    assert store.authenticate("oauth@example.invalid", us.OAUTH_NO_PASSWORD) is None


def test_normal_account_still_has_usable_password(store):
    user = store.create_user("plain2@example.invalid", GOOD, "P", status="active")
    assert us.has_usable_password(user["password_hash"])
    assert store.authenticate("plain2@example.invalid", GOOD)["id"] == user["id"]


# ---------- 配置开关 ----------

def test_unconfigured_provider_is_invisible(store):
    assert us.oauth_enabled_providers() == []
    assert us.oauth_client("github") is None
    assert us.oauth_client("nope") is None


def test_partial_config_does_not_count(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "only-id")
    monkeypatch.delenv("GITHUB_CLIENT_SECRET", raising=False)
    assert us.oauth_client("github") is None


def test_public_config_lists_only_configured(client, configured):
    monkeypatch_providers = client.get("/api/auth/public-config").get_json()["oauth_providers"]
    assert set(monkeypatch_providers) == {"github", "google"}


def test_public_config_empty_when_nothing_configured(client):
    assert client.get("/api/auth/public-config").get_json()["oauth_providers"] == []


def test_redirect_uri_ignores_host_header(configured, client):
    """回调地址必须来自配置，不能用 Host —— Host 是客户端可控的。"""
    assert us.oauth_redirect_uri("github") == "https://artcat.uk/api/auth/oauth/github/callback"
    r = client.get("/api/auth/oauth/github/start", headers={"Host": "evil.example"})
    assert r.status_code == 302
    assert "redirect_uri=https%3A%2F%2Fartcat.uk%2F" in r.headers["Location"]


# ---------- state ----------

def test_state_is_one_time(store):
    state = store.new_oauth_state("github")
    assert store.consume_oauth_state(state, "github") is True
    assert store.consume_oauth_state(state, "github") is False


def test_state_rejects_wrong_provider(store):
    state = store.new_oauth_state("github")
    assert store.consume_oauth_state(state, "google") is False
    # 消费失败也删掉：不能被拿去做第二次尝试
    assert store.consume_oauth_state(state, "github") is False


def test_state_expires(store):
    state = store.new_oauth_state("github", ttl=-1)
    assert store.consume_oauth_state(state, "github") is False


# ---------- start ----------

def test_start_without_config_returns_error_code(client):
    r = client.get("/api/auth/oauth/github/start")
    assert r.status_code == 302
    assert "oauth_error=not_configured" in r.headers["Location"]


def test_start_redirects_and_sets_state_cookie(client, store, configured):
    r = client.get("/api/auth/oauth/github/start")
    assert r.status_code == 302
    loc = r.headers["Location"]
    assert loc.startswith("https://github.com/login/oauth/authorize?")
    assert "state=" in loc and "scope=read%3Auser+user%3Aemail" in loc
    state = _state_from(client)
    # DB 里必须真有一条，且属于 github
    with store.connect() as con:
        row = con.execute("SELECT provider FROM oauth_states WHERE state=?", (state,)).fetchone()
    assert row["provider"] == "github"


# ---------- callback ----------

def test_callback_without_state_is_rejected(client, configured):
    r = client.get("/api/auth/oauth/github/callback?code=abc")
    assert "oauth_error=state_mismatch" in r.headers["Location"]


def test_callback_state_must_match_cookie(client, configured):
    """攻击者拿自己的 state 骗受害者点链接：cookie 里没有，必须拒绝。"""
    client.get("/api/auth/oauth/github/start")
    r = client.get("/api/auth/oauth/github/callback?code=abc&state=attacker-state")
    assert "oauth_error=state_mismatch" in r.headers["Location"]


def test_callback_creates_pending_user_and_session(client, store, configured, monkeypatch):
    monkeypatch.setattr(us, "oauth_fetch_profile", lambda p, c, r: _profile())
    client.get("/api/auth/oauth/github/start")
    state = _state_from(client)
    r = client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    assert r.status_code == 302
    assert r.headers["Location"] == "/"
    assert client.get_cookie(us.SESSION_COOKIE) is not None
    user = store.get_user_by_email("new@example.invalid")
    assert user["status"] == "pending"          # 按约定等管理员审批
    assert user["password_hash"] == us.OAUTH_NO_PASSWORD
    assert store.oauth_identity("github", "42")["user_id"] == user["id"]


def test_second_login_reuses_same_user(client, store, configured, monkeypatch):
    monkeypatch.setattr(us, "oauth_fetch_profile", lambda p, c, r: _profile())
    for _ in range(2):
        client.get("/api/auth/oauth/github/start")
        state = _state_from(client)
        client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    rows = [u for u in store.list_users() if u["email"] == "new@example.invalid"]
    assert len(rows) == 1


def test_existing_email_gets_bound_not_duplicated(client, store, configured, monkeypatch):
    existing = store.create_user("old@example.invalid", GOOD, "Old", status="active")
    monkeypatch.setattr(us, "oauth_fetch_profile", lambda p, c, r: _profile(email="old@example.invalid"))
    client.get("/api/auth/oauth/github/start")
    state = _state_from(client)
    client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    assert len([u for u in store.list_users() if u["email"] == "old@example.invalid"]) == 1
    assert store.oauth_identity("github", "42")["user_id"] == existing["id"]
    # 密码登录照旧可用：绑定不该动密码
    assert store.authenticate("old@example.invalid", GOOD)["id"] == existing["id"]


def test_blocked_user_is_refused(client, store, configured, monkeypatch):
    blocked = store.create_user("blocked@example.invalid", GOOD, "B", status="active")
    store.set_status(blocked["id"], "blocked")
    monkeypatch.setattr(us, "oauth_fetch_profile", lambda p, c, r: _profile(email="blocked@example.invalid"))
    client.get("/api/auth/oauth/github/start")
    state = _state_from(client)
    r = client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    assert "oauth_error=blocked" in r.headers["Location"]
    assert client.get_cookie(us.SESSION_COOKIE) is None


def test_provider_failure_consumes_state(client, configured, monkeypatch):
    def boom(p, c, r):
        raise RuntimeError("token endpoint down")
    monkeypatch.setattr(us, "oauth_fetch_profile", boom)
    client.get("/api/auth/oauth/github/start")
    state = _state_from(client)
    r = client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    assert "oauth_error=provider_error" in r.headers["Location"]
    # state 已消费：同一个不能再用
    r2 = client.get(f"/api/auth/oauth/github/callback?code=abc&state={state}")
    assert "oauth_error=state_expired" in r2.headers["Location"]


def test_user_cancel_is_reported(client, configured):
    client.get("/api/auth/oauth/github/start")
    state = _state_from(client)
    r = client.get(f"/api/auth/oauth/github/callback?error=access_denied&state={state}")
    assert "oauth_error=denied" in r.headers["Location"]


# ---------- profile 解析：只信验证过的邮箱 ----------

def test_github_requires_verified_email(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "sec")

    def fake(url, data=None, headers=None, timeout=15.0):
        if url.endswith("/login/oauth/access_token"):
            return {"access_token": "t"}
        if url.endswith("/user/emails"):
            return [{"email": "unverified@example.invalid", "verified": False, "primary": True}]
        return {"id": 7, "login": "octo", "name": "Octo"}
    monkeypatch.setattr(us, "_oauth_http_json", fake)
    with pytest.raises(RuntimeError):
        us.oauth_fetch_profile("github", "code", "https://artcat.uk/cb")


def test_github_picks_primary_verified_email(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "sec")

    def fake(url, data=None, headers=None, timeout=15.0):
        if url.endswith("/login/oauth/access_token"):
            return {"access_token": "t"}
        if url.endswith("/user/emails"):
            return [
                {"email": "second@example.invalid", "verified": True, "primary": False},
                {"email": "Primary@Example.invalid", "verified": True, "primary": True},
                {"email": "unverified@example.invalid", "verified": False, "primary": False},
            ]
        return {"id": 7, "login": "octo", "name": "Octo"}
    monkeypatch.setattr(us, "_oauth_http_json", fake)
    got = us.oauth_fetch_profile("github", "code", "https://artcat.uk/cb")
    assert got == {"subject": "7", "email": "primary@example.invalid", "name": "Octo"}


def test_google_rejects_unverified_email(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "sec")

    def fake(url, data=None, headers=None, timeout=15.0):
        if url == "https://oauth2.googleapis.com/token":
            return {"access_token": "t"}
        return {"sub": "9", "email": "g@example.invalid", "email_verified": False, "name": "G"}
    monkeypatch.setattr(us, "_oauth_http_json", fake)
    with pytest.raises(RuntimeError):
        us.oauth_fetch_profile("google", "code", "https://artcat.uk/cb")


def test_google_accepts_verified_email(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "sec")

    def fake(url, data=None, headers=None, timeout=15.0):
        if url == "https://oauth2.googleapis.com/token":
            return {"access_token": "t"}
        return {"sub": "9", "email": "G@Example.invalid", "email_verified": True, "name": "G"}
    monkeypatch.setattr(us, "_oauth_http_json", fake)
    assert us.oauth_fetch_profile("google", "code", "https://artcat.uk/cb") == {
        "subject": "9", "email": "g@example.invalid", "name": "G"}
