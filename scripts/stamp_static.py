"""把 index.html 里 app.css / app.js 的 ?v= 重新算成文件内容哈希。

改了 app.css 或 app.js 之后必须跑一次，否则浏览器会拿着 7 天缓存继续用旧文件。
忘了跑也不会静默出错：tests/test_static_split.py 会断言 ?v= 与文件哈希一致。
"""
import hashlib
import re
import sys
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
HTML = STATIC / "index.html"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def main() -> int:
    html = HTML.read_text(encoding="utf-8")
    changed = []
    for name in ("app.css", "app.js"):
        target = STATIC / name
        if not target.is_file():
            print(f"缺少 {target}，先跑 scripts/split_static.py")
            return 1
        want = digest(target)
        pattern = re.compile(r"(/static/" + re.escape(name) + r"\?v=)([0-9a-f]*)")
        found = pattern.search(html)
        if not found:
            print(f"index.html 里找不到 {name} 的引用")
            return 2
        if found.group(2) != want:
            html = pattern.sub(lambda m: m.group(1) + want, html)
            changed.append((name, found.group(2), want))
    if changed:
        HTML.write_text(html, encoding="utf-8", newline="\n")
        for name, old, new in changed:
            print(f"{name}: v={old} -> v={new}")
    else:
        print("已是最新，无需改动")
    return 0


if __name__ == "__main__":
    sys.exit(main())
