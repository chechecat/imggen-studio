"""安全响应头。

CSP 是有意保守的：站点大量使用内联 <script> 和 innerHTML，
直接限定 script-src 会把界面打挂。所以只开不影响脚本执行的指令，
重点是 frame-ancestors（防点击劫持）。
"""
import pytest

import app as studio


@pytest.fixture
def client():
    studio.app.config["TESTING"] = True
    return studio.app.test_client()


def test_frame_ancestors_blocks_clickjacking(client):
    r = client.get("/login")
    csp = r.headers.get("Content-Security-Policy", "")
    assert "frame-ancestors 'none'" in csp
    assert r.headers.get("X-Frame-Options") == "DENY"


def test_no_script_src_restriction(client):
    """故意不限制 script-src —— 一旦加上，内联脚本全部失效。"""
    csp = client.get("/login").headers.get("Content-Security-Policy", "")
    assert "script-src" not in csp
    assert "default-src" not in csp


def test_nosniff_and_referrer_policy(client):
    r = client.get("/login")
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_permissions_policy_locks_sensors(client):
    pp = client.get("/login").headers.get("Permissions-Policy", "")
    for feature in ("camera=()", "microphone=()", "geolocation=()", "payment=()"):
        assert feature in pp


def test_hsts_only_over_https(client):
    """回源是 http：没有 X-Forwarded-Proto 时不能发 HSTS。"""
    assert "Strict-Transport-Security" not in client.get("/login").headers
    r = client.get("/login", headers={"X-Forwarded-Proto": "https"})
    hsts = r.headers.get("Strict-Transport-Security", "")
    assert "max-age=31536000" in hsts


def test_base_and_form_action_locked(client):
    csp = client.get("/login").headers.get("Content-Security-Policy", "")
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp
    assert "object-src 'none'" in csp


def test_headers_apply_to_api_too(client):
    r = client.get("/api/auth/public-config")
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
