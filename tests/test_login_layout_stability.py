"""登录页"整页先低后高、弹一下"的回归测试。

背景（2026-12-10 用户二次反馈）：CLS 已经报 0，但 Windows Chrome 里仍能看到整页往上跳。
查到两个真实机制，都不是 CLS 能抓到的：

1) 卡片原来靠 `body { display:grid; place-items:center; min-height:100dvh }` 居中。
   body 的高度是 auto + min-height，文档一旦长高，居中就重算 ——
   实测往 body 末尾插一个 120px 的块，卡片 top 从 177 掉到 68（-109px）。
   Cloudflare 检测脚本、浏览器扩展只要往 body 里塞任何有高度的节点，就会这样。

2) HTML 是分批到达的。慢网下浏览器边收边排版，卡片先只有半截（矮 → 居中位置靠下），
   后面的字节到了再长高，看起来就是"整页先偏下、然后弹上去"。
   限速 24KB/s 实测：卡片高度 477→510，top 193→177。

修法：
- 卡片放进 `.auth-frame`（position:fixed + 100dvh），位置只由视口决定，
  文档高度变化、body 里被插入节点都不再影响它；
- 卡片先 `visibility:hidden`，等 `</main>` 解析完（卡片 HTML 到齐）再一次性显示，
  用户看到的是"一次性出现在最终位置"，而不是"边长高边往上跳"。

要守住：
1. 居中容器必须是那个固定层，不能再退回 body 的 grid 居中；
2. 卡片在 `</main>` 之前不可见，`</main>` 之后立刻可见；
3. 4 秒兜底必须在（万一末尾脚本没执行，不能一直白屏）;
4. 这些标记要真的出现在 Flask 渲染出来的 HTML 里，不只是静态文件里。
"""
import re

import pytest


@pytest.fixture
def studio():
    import app as studio_app
    studio_app.app.config["TESTING"] = True
    return studio_app


def render(studio, monkeypatch, providers=("github",)):
    monkeypatch.setattr(studio, "oauth_enabled_providers", lambda: list(providers))
    monkeypatch.setitem(studio._LOGIN_HTML_CACHE, "mtime", None)
    c = studio.app.test_client()
    r = c.get("/")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def css_rule(html, selector):
    """粗略取出 `<selector> { ... }` 的声明块（selector 需完整匹配，避免命中 .auth-frame 里嵌的名字）。"""
    m = re.search(re.escape(selector) + r"\s*\{([^{}]*)\}", html)
    return m.group(1) if m else ""


# ---------- 1) 居中容器必须是固定层 ----------

def test_card_wraps_in_a_viewport_anchored_frame(studio, monkeypatch):
    html = render(studio, monkeypatch)
    assert re.search(r'<div class="auth-frame">\s*<main class="auth-shell">', html), \
        "卡片必须包在 .auth-frame 里（这个层才是居中容器）"


def test_frame_is_pinned_to_the_viewport(studio, monkeypatch):
    html = render(studio, monkeypatch)
    frame = css_rule(html, ".auth-frame")
    assert "position: fixed" in frame, "居中容器必须脱离文档流，否则文档一长高就跟着跑"
    assert "100dvh" in frame, "高度要按视口算，并且要跟 100dvh 走"
    assert "overflow: auto" in frame, "卡片比视口高时还得能滚到"


def test_frame_paints_the_background(studio, monkeypatch):
    """固定层带背景，顺带把第三方往 body 里塞的东西挡在后面。"""
    html = render(studio, monkeypatch)
    assert "background: inherit" in css_rule(html, ".auth-frame")


def test_body_stops_being_the_centering_container(studio, monkeypatch):
    """body 一旦重新用 grid 居中，就又回到"插个节点整页上移"的老路上。"""
    html = render(studio, monkeypatch)
    body = css_rule(html, "body")
    assert "place-items" not in body, body
    assert "display: grid" not in body, body
    assert "min-height: 100dvh" not in body, "body 不该再靠 100dvh 撑高来居中"


# ---------- 2) 卡片等自己的 HTML 到齐再显示 ----------

def test_card_is_hidden_until_markup_is_complete(studio, monkeypatch):
    html = render(studio, monkeypatch)
    assert ".auth-boot .auth-shell { visibility: hidden; }" in html

    boot = html.index("classList.add('auth-boot')")
    head_end = html.index("</head>")
    main_end = html.index("</main>")
    reveal = html.index("classList.remove('auth-boot')", head_end)
    assert boot < head_end, "必须在 head 里就把卡片藏起来，不能等 body 开始解析"
    assert reveal > main_end, "</main> 之前不能显示，否则慢网下还是会长高一次"


def test_reveal_happens_before_page_scripts(studio, monkeypatch):
    """显示要越早越好：紧贴 </main>，别等页面主脚本跑完。"""
    html = render(studio, monkeypatch)
    head_end = html.index("</head>")
    reveal = html.index("classList.remove('auth-boot')", head_end)
    page_js = html.index("const $ = (s) => document.querySelector(s)")
    assert reveal < page_js


def test_fallback_timeout_prevents_a_blank_page(studio, monkeypatch):
    html = render(studio, monkeypatch)
    add = html.index("classList.add('auth-boot')")
    window = html[add:add + 400]
    assert "4000" in window, "必须留兜底定时器，代理截断时不能一直白屏"


# ---------- 3) 卡片完整、按钮还在 ----------

def test_card_still_contains_every_control(studio, monkeypatch):
    html = render(studio, monkeypatch)
    for needle in ('id="submit-btn"', 'id="auth-email"', 'id="auth-password"',
                   'class="oauth-btn"', 'id="tab-register"'):
        assert needle in html, needle


def test_only_one_main_element(studio, monkeypatch):
    """结构改动别把 main 复制成两份。"""
    html = render(studio, monkeypatch)
    assert html.count("<main ") == 1 and html.count("</main>") == 1
