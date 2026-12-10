"""审计 out/ 里哪些成品带本站水印（被参考图污染的那批）。

用途：改完「下载跟所见一致」之后，这套水印不会再从下载入口传播。
但之前已经生成的那批图里，有些把水印继承进了像素——它们无法靠改代码救回来，
只能识别出来、换成干净素材重生成。

用法：
    python scripts/audit_watermark.py            # 只统计
    python scripts/audit_watermark.py --list     # 连文件路径一起列
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from watermark_detect import CORR_WATERMARKED, watermark_correlation  # noqa: E402

OUT = ROOT / "out"
SUFFIXES = {".png", ".webp", ".jpg", ".jpeg"}


def main() -> int:
    show_list = "--list" in sys.argv
    if not OUT.is_dir():
        print("没有 out/ 目录")
        return 1

    dirty = []
    clean = 0
    failed = 0
    for job in sorted(OUT.iterdir()):
        if not job.is_dir():
            continue
        for f in sorted(job.iterdir()):
            if f.suffix.lower() not in SUFFIXES:
                continue
            try:
                corr = watermark_correlation(f)
            except Exception:  # noqa: BLE001
                failed += 1
                continue
            if corr > CORR_WATERMARKED:
                dirty.append((corr, f))
            else:
                clean += 1

    print("干净: %d   疑似带水印: %d   读不了: %d" % (clean, len(dirty), failed))
    if dirty:
        print()
        dirty.sort(reverse=True)
        shown = dirty if show_list else dirty[:15]
        for corr, f in shown:
            print("  %.3f  %s" % (corr, f.relative_to(ROOT)))
        if not show_list and len(dirty) > len(shown):
            print("  …还有 %d 个（加 --list 看全部）" % (len(dirty) - len(shown)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
