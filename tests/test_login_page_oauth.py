"""登录页的社交登录按钮必须服务端渲染，不能等 JS 插进来。

背景（2026-12-10 用户反馈）：刷新登录页时"页面闪一下，GitHub 按钮弹出来"。
实测：按钮出现于导航后 1263ms，并且触发了一次影响 `.auth-shell`（整张卡片）
的布局位移。原因是 HTML 先按"没有社交登录"排版，等
`fetch(api/auth/public-config)` 回来才插入按钮、整卡重排。

修法：provider 列表在服务端确定并直接写进 HTML，首帧布局即最终布局。

要守住：
1. 配了 provider → HTML 里就有 `<a class="oauth-btn">`，且不受 JS 影响；
2. 没配 → 整块保持 hidden，不留空白；
3. 不认识的 provider 一律过滤；
4. 占位符不能泄漏到响应里；
5. 页面依然 no-store + Vary: Cookie（内容随登录态变，这条不能回退）。
"""
import re

import pytest


@pytest.fixture
def studio():
    import app as studio_app
    studio_app.app.config["TESTING"] = True
    return studio_app


def render(studio, monkeypatch, providers):
    """按给定的 provider 列表渲染登录页，返回 (html, 响应对象)。"""
    monkeypatch.setattr(studio, "oauth_enabled_providers", lambda: list(providers))
    monkeypatch.setitem(studio._LOGIN_HTML_CACHE, "mtime", None)
    c = studio.app.test_client()
    r = c.get("/")
    return r.get_data(as_text=True), r


def anchors(html):
    return re.findall(r'<a class="oauth-btn" href="([^"]+)"', html)


# ---------- 服务端渲染 ----------

def test_github_button_is_in_the_html_itself(studio, monkeypatch):
    html, r = render(studio, monkeypatch, ["github"])
    assert r.status_code == 200
    assert anchors(html) == ["api/auth/oauth/github/start"]
    assert "使用 GitHub 登录" in html
    assert "<svg" in html, "按钮里要有图标，否则会先渲染成纯文字再变"


def test_two_providers_render_in_order(studio, monkeypatch):
    html, _ = render(studio, monkeypatch, ["github", "google"])
    assert anchors(html) == ["api/auth/oauth/github/start",
                             "api/auth/oauth/google/start"]


def test_block_is_visible_when_configured(studio, monkeypatch):
    html, _ = render(studio, monkeypatch, ["github"])
    assert 'id="oauth-block" hidden' not in html, "配置了就必须一开始就显示，不能等 JS"


# ---------- 没配置时不留空白 ----------

def test_block_stays_hidden_without_providers(studio, monkeypatch):
    html, _ = render(studio, monkeypatch, [])
    assert 'id="oauth-block" hidden' in html
    assert anchors(html) == []


def test_unknown_provider_is_filtered(studio, monkeypatch):
    html, _ = render(studio, monkeypatch, ["github", "wechat"])
    assert anchors(html) == ["api/auth/oauth/github/start"]
    assert "wechat" not in html


# ---------- 占位符不能泄漏 ----------

def test_placeholder_never_leaks(studio, monkeypatch):
    for providers in ([], ["github"], ["github", "google"]):
        html, _ = render(studio, monkeypatch, providers)
        assert "<!--OAUTH_BUTTONS-->" not in html, providers


# ---------- 页面缓存策略不能回退 ----------

def test_login_page_still_uncacheable(studio, monkeypatch):
    _, r = render(studio, monkeypatch, ["github"])
    assert "no-store" in r.headers.get("Cache-Control", "")
    assert "cookie" in r.headers.get("Vary", "").lower()
    assert r.headers.get("Content-Type", "").startswith("text/html")


def test_logged_in_user_still_gets_studio(studio):
    """有会话时不能误发登录页 —— 这条曾经因条件请求出过事故。"""
    import uuid
    store = studio.USER_STORE
    email = f"probe-login-{uuid.uuid4().hex[:8]}@example.invalid"
    user = store.create_user(email, "Field-Note-7q4v", "P", status="active")
    token, _ = store.create_session(user["id"], "127.0.0.1", "probe-login-render")
    try:
        c = studio.app.test_client()
        # 用 set_cookie 而不是手写 Cookie 头：测试客户端的 cookie jar 会盖掉原始头
        c.set_cookie("imggen_session", token)
        body = c.get("/").get_data(as_text=True)
        assert 'id="view-workbench"' in body or "studio-sidebar" in body
        assert "使用 GitHub 登录" not in body, "工作台不该带登录页的社交按钮"
    finally:
        store.delete_session(token)
        store.delete_user(user["id"])
