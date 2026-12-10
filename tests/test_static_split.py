"""静态资源拆分后的守卫：防止 index.html 与 app.css/app.js 悄悄分叉。

背景（2026-12-10）：单文件 index.html 732KB，国内直连 0.4–2.5KB/s，
一次打开要 86 秒到 7 分钟。拆成 壳 + app.css + app.js 后，
CSS/JS 能 7 天长缓存，壳走 no-cache 每次只回 304。

拆分带来一个新风险：**改了 app.css/app.js 却忘了更新 ?v=**，
浏览器会拿着 7 天缓存继续用旧文件，而且完全不报错。
这条测试就是为了让这种失误立刻失败。
"""
import hashlib
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
INDEX = STATIC / "index.html"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def test_index_has_no_big_inline_css():
    """样式必须外置：内联 CSS 会让 HTML 壳每次变化都带着 238KB。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "<style" not in html, "样式又回到内联了，壳会变胖且无法长缓存"


def test_index_keeps_only_the_early_auth_inline_script():
    """只允许保留那条 90 字节的早起鉴权脚本（要在解析大脚本前发出请求）。"""
    html = INDEX.read_text(encoding="utf-8")
    inline = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert len(inline) == 1, f"内联脚本数量应为 1，实际 {len(inline)}"
    assert "window.__earlyAuthPromise" in inline[0]
    assert len(inline[0].encode()) < 500, "早起脚本必须很小，否则会拖慢首屏"


def test_index_references_external_assets():
    html = INDEX.read_text(encoding="utf-8")
    assert re.search(r'href="/static/app\.css\?v=[0-9a-f]{6,}"', html), "缺少 app.css 引用或有哈希"
    assert re.search(r'src="/static/app\.js\?v=[0-9a-f]{6,}"', html), "缺少 app.js 引用或有哈希"


def test_asset_files_exist_and_are_substantial():
    for name, floor in (("app.css", 100_000), ("app.js", 200_000)):
        p = STATIC / name
        assert p.is_file(), f"缺少 {name}"
        assert p.stat().st_size >= floor, f"{name} 只有 {p.stat().st_size} 字节，疑似被截断"


def test_version_query_matches_file_hash():
    """改了 app.css/app.js 没跑 scripts/stamp_static.py 就会在这里失败。"""
    html = INDEX.read_text(encoding="utf-8")
    for name in ("app.css", "app.js"):
        m = re.search(r"/static/" + re.escape(name) + r"\?v=([0-9a-f]+)", html)
        assert m, f"{name} 没有版本号"
        want = digest(STATIC / name)
        assert m.group(1) == want, (
            f"{name} 的 ?v={m.group(1)} 与文件实际哈希 {want} 不一致；"
            "请运行 python scripts/stamp_static.py")


def test_index_is_much_smaller_than_before():
    """拆分后壳应该显著变小；如果又长回去，说明有人把代码搬回 HTML 了。"""
    size = INDEX.stat().st_size
    assert size < 200_000, f"index.html 已 {size} 字节，拆分效果被破坏了"


def test_index_still_structurally_intact():
    """搬家不能搬坏标签：对话框和分区必须成对。"""
    html = INDEX.read_text(encoding="utf-8")
    assert html.count("<dialog") == html.count("</dialog>")
    assert html.count("<section") == html.count("</section>")
    assert html.count("<dialog") >= 10, "对话框数量骤减，疑似截断"
