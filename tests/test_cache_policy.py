"""页面缓存策略：内容随登录态变，绝不能靠 304 复用旧页面。

背景（2026-12-10 真实事故）：
  给 `/` 配了 `no-cache` 之后，浏览器会带 If-Modified-Since 回来。
  `/` 既可能返回 index.html（工作台）也可能返回 login.html（登录页）：
    未登录：登录页 mtime 12:25 → 服务端判断「没比缓存的 15:05 更新」→ 304
  浏览器于是继续显示缓存里的工作台，用户看到「登录页消失了」。
  Cloudflare 还会剥掉 ETag，浏览器只能退回 If-Modified-Since，正好撞上。

要守住：
1. `/` 与 `/login` 不做条件请求 —— 无论带什么 If-Modified-Since 都回 200 + 正确内容；
2. 这两个 URL 用 no-store（不可缓存）并带 Vary: Cookie；
3. app.css / app.js / 图片仍然长缓存，提速靠它们而不是 HTML；
4. 服装图集保持 7 天。
"""
import pytest


@pytest.fixture
def client():
    import app as studio
    studio.app.config["TESTING"] = True
    return studio.app.test_client()


def cc(resp):
    return resp.headers.get("Cache-Control", "")


# ---------- 事故回归：条件请求不能串页 ----------

def test_anonymous_root_ignores_stale_validator(client):
    """未登录 + 带「未来」的 If-Modified-Since，必须回 200 登录页而不是 304。

    这是本次事故的最小复现：浏览器缓存了工作台，用户登出后访问 /，
    如果服务端回 304，用户就永远看不到登录页。
    """
    future = "Thu, 10 Dec 2030 00:00:00 GMT"
    r = client.get("/", headers={"If-Modified-Since": future})
    assert r.status_code == 200, "回 304 就等于把登录页藏起来了"
    body = r.get_data(as_text=True)
    assert "<title>登录" in body, "未登录时必须返回登录页"


def test_login_path_ignores_stale_validator(client):
    future = "Thu, 10 Dec 2030 00:00:00 GMT"
    r = client.get("/login", headers={"If-Modified-Since": future})
    assert r.status_code == 200
    assert "<title>登录" in r.get_data(as_text=True)


def test_root_never_returns_304_even_with_matching_etag(client):
    """ETag 对上也不能 304：这条 URL 的内容不由文件时间决定，而由登录态决定。"""
    first = client.get("/")
    etag = first.headers.get("ETag")
    headers = {"If-None-Match": etag} if etag else {}
    r = client.get("/", headers=headers)
    assert r.status_code == 200
    assert "<title>登录" in r.get_data(as_text=True)


# ---------- 头部分档 ----------

def test_pages_are_not_cacheable(client):
    for path in ("/", "/login", "/static/index.html"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "no-store" in cc(r), (path, cc(r))
        assert "max-age=604800" not in cc(r), path


def test_pages_vary_on_cookie(client):
    """同一 URL 有两种内容，必须声明 Vary: Cookie，避免中间层混用。"""
    r = client.get("/")
    assert "cookie" in r.headers.get("Vary", "").lower()


def test_static_assets_stay_long_cached(client):
    for path in ("/static/app.css", "/static/app.js", "/static/img/costume-placeholder.jpg"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "public" in cc(r) and "max-age=604800" in cc(r), (path, cc(r))


def test_costume_sheets_keep_policy(client):
    r = client.get("/static/costume_sheets/missing.webp")
    assert "max-age=604800" in cc(r)
