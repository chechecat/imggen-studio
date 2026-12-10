"""缓存策略分档：页面允许 304，静态资源长缓存。

背景（2026-12-10 实测）：原来 /、/login 和整个 /static 都是
`no-store, must-revalidate`，连条件请求都禁掉。前端是单文件 732KB 的 HTML
（gzip 后 246KB），国内直连只有 2.5KB/s —— 每次打开要 86–99 秒，
美国 VPS 只要 0.17 秒。no-store 把「打不开」变成了常态。

要守住：
1. HTML 页面给 no-cache（每次验证，但能命中 304，不再重传整页）；
2. 静态资源（图片/字体/svg）给长缓存，别让浏览器反复问；
3. 服装图集保持原有 7 天策略；
4. 部署新版后必须能拿到新内容 —— ETag 随文件变化。
"""
import pytest


@pytest.fixture
def client():
    import app as studio
    studio.app.config["TESTING"] = True
    return studio.app.test_client()


def cc(resp):
    return resp.headers.get("Cache-Control", "")


def test_index_page_allows_revalidation(client):
    """首页是 HTML 且随登录态变化：必须每次确认，但不能禁掉 304。"""
    r = client.get("/")
    assert r.status_code == 200
    assert "no-cache" in cc(r)
    assert "no-store" not in cc(r), "no-store 会让国内用户每次重传 246KB"


def test_login_page_allows_revalidation(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert "no-cache" in cc(r)
    assert "no-store" not in cc(r)


def test_static_html_is_revalidated_not_long_cached(client):
    """/static/index.html 也是页面，不能被 7 天长缓存钉死。"""
    r = client.get("/static/index.html")
    assert r.status_code == 200
    assert "no-cache" in cc(r)
    assert "max-age=604800" not in cc(r)


def test_static_assets_are_long_cached(client):
    """svg/图片这类内容不变，给长缓存（缺文件时看 404 也带同样的头）。"""
    for path in ("/static/missing-icon.svg", "/static/missing.webp"):
        r = client.get(path)
        assert "public" in cc(r) and "max-age=604800" in cc(r), (path, cc(r))


def test_costume_sheets_keep_their_own_policy(client):
    r = client.get("/static/costume_sheets/missing.webp")
    assert "max-age=604800" in cc(r)


def test_page_supports_conditional_request():
    """ETag 必须跟着文件内容/时间走：部署新版后用户才能拿到新页面。"""
    import app as studio
    studio.app.config["TESTING"] = True
    c = studio.app.test_client()
    first = c.get("/login")
    etag = first.headers.get("ETag")
    assert etag, "没有 ETag 就没法回 304，整页会被重传"
    second = c.get("/login", headers={"If-None-Match": etag})
    assert second.status_code == 304, second.status_code
    assert second.get_data() == b"", "304 不该带正文"
