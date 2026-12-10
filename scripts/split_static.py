"""把单文件 static/index.html 拆成 壳 + app.css + app.js。

为什么要拆（2026-12-10 实测）：
  index.html 单文件 732KB（gzip 后 246KB），国内直连只有 0.4–2.5KB/s，
  一次打开要 86 秒到 7 分钟。更糟的是它曾被 no-store 禁缓存，**每次刷新都重来**。

  拆开后：
    - 壳 ~95KB：改一次就变，走 no-cache（每次验证，但能命中 304）
    - app.css / app.js：带 ?v=<内容哈希>，7 天长缓存
  第二次访问只需 3 个 304（几百字节），CSS/JS 直接从磁盘缓存出。
  首次访问也从「一条串行 246KB」变成「3 条并行」。

安全性核对（已在真实文件上验证，脚本每次也会复查）：
  - CSS 里只有 1 个 url()，且是 data: URI —— 不会因换目录而失效
  - JS 里没有 import()/new Worker/document.write —— 没有依赖相对路径的加载
  - 早起鉴权脚本（90 字节）保留内联：它必须在解析大脚本前就发出 /api/auth/me
"""
import hashlib
import re
import sys
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
HTML = STATIC / "index.html"
CSS_OUT = STATIC / "app.css"
JS_OUT = STATIC / "app.js"

EARLY_MARK = "window.__earlyAuthPromise"


def digest(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:10]


def main() -> int:
    html = HTML.read_text(encoding="utf-8")

    style_open = html.find("<style")
    if style_open < 0:
        print("已经拆过：找不到 <style> 块")
        return 1
    style_body_start = html.find(">", style_open) + 1
    style_close = html.find("</style>", style_body_start)
    css = html[style_body_start:style_close]
    style_tag_end = style_close + len("</style>")

    scripts = []
    pos = 0
    while True:
        s = html.find("<script", pos)
        if s < 0:
            break
        body_start = html.find(">", s) + 1
        e = html.find("</script>", body_start)
        if e < 0:
            break
        scripts.append((s, body_start, e, e + len("</script>")))
        pos = e + len("</script>")

    # 取「正文最长的那一段」作为要外置的主脚本。
    # 不能用 EARLY_MARK 反向排除：大脚本里也会引用 window.__earlyAuthPromise，
    # 一排除就把主脚本也排掉了（第一次跑就踩了这个坑）。
    big = None
    for s, bs, e, te in scripts:
        if big is None or (e - bs) > (big[2] - big[1]):
            big = (s, bs, e, te)

    if big is None or (big[2] - big[1]) < 10000:
        print("找不到要外置的大脚本（最大正文 %s 字节）"
              % (0 if big is None else big[2] - big[1]))
        return 3

    keep_inline = [html[bs:e] for s, bs, e, te in scripts
                   if (s, bs, e, te) != big and EARLY_MARK in html[bs:e]]
    if not keep_inline:
        print("警告：没有保留内联的早起鉴权脚本，请确认")

    urls = [u.strip("'\"") for u in re.findall(r"url\(([^)]*)\)", css)]
    if "@import" in css or any(not u.startswith("data:") for u in urls):
        print("CSS 含非 data: 的外部引用，换目录会失效，中止：")
        for u in urls[:10]:
            print("   ", u[:100])
        return 4

    js = html[big[1]:big[2]]
    for bad in ("new Worker", "document.write", "import("):
        if bad in js:
            print(f"JS 含 {bad}，可能依赖相对路径，中止")
            return 5

    css_hash = digest(css)
    js_hash = digest(js)
    CSS_OUT.write_text(css, encoding="utf-8", newline="\n")
    JS_OUT.write_text(js, encoding="utf-8", newline="\n")

    # 从后往前替换，避免前面的替换让后面的偏移量失效
    html = (html[:big[0]] + f'<script src="/static/app.js?v={js_hash}"></script>'
            + html[big[3]:])
    html = (html[:style_open] + f'<link rel="stylesheet" href="/static/app.css?v={css_hash}">'
            + html[style_tag_end:])

    HTML.write_text(html, encoding="utf-8", newline="\n")

    print("app.css  %8d bytes  v=%s" % (len(css.encode()), css_hash))
    print("app.js   %8d bytes  v=%s" % (len(js.encode()), js_hash))
    print("index    %8d bytes（原 732361）" % len(html.encode()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
