"""下载成品水印检测。

背景（2026-12-10 实测）：用户把下载下来的成品图（带「AI 生成」网格水印）
当参考图回传，生成结果会把这套水印继承下来。之后再叠上显示水印，
就出现"关掉水印还剩一层、只是变浅"的现象。

检测原理：水印的网格位置、字号、旋转角都是确定的，所以可以逐格算「预期位移」
和实际像素残差求归一化相关。水印是亮度自适应染色的（暗处 248 / 亮处 28），
符号随内容翻转，所以不能简单叠加平均，必须先按每格亮度推断符号。

只依赖 Pillow。纯 Python，单张 704x1504 约 0.1~0.3s。
"""
from __future__ import annotations

from pathlib import Path

STAMP_FONT = Path(__file__).with_name("assets") / "watermark-sans.ttf"
STAMP_LABEL = "AI 生成"

# 判定阈值：实测带水印样本 +0.28~+0.39，干净样本 +0.03，正对照 +0.43
CORR_WATERMARKED = 0.15


def _build_stamp(short_edge: int):
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(str(STAMP_FONT), max(8, round(short_edge * 0.029)))
    left, top, right, bottom = font.getbbox(STAMP_LABEL)
    stamp = Image.new("L", (right - left + 4, bottom - top + 4))
    ImageDraw.Draw(stamp).text((2 - left, 2 - top), STAMP_LABEL, font=font, fill=45)
    return stamp.rotate(25, resample=Image.Resampling.BICUBIC, expand=True)


def _positions(width: int, height: int, stamp) -> list[tuple[int, int]]:
    row_gap = max(stamp.height + 4, round(min(width, height) * 0.25))
    col_gap = max(stamp.width + 4, round(min(width, height) * 0.25))
    spots = []
    for row, center_y in enumerate(range(row_gap // 2, height, row_gap)):
        offset = col_gap // 2 if row % 2 else 0
        for center_x in range(col_gap // 2 + offset, width, col_gap):
            x = center_x - stamp.width // 2
            y = center_y - stamp.height // 2
            if x < 0 or y < 0 or x + stamp.width > width or y + stamp.height > height:
                continue
            spots.append((x, y))
    return spots


def watermark_correlation(path: Path | str, max_side: int = 2000) -> float:
    """返回水印相关系数。>0.15 基本可以认为图里带有本站水印。

    大图先等比缩小到 max_side 以内：水印是按短边比例定位的，
    缩小后网格仍是同一套比例，相关系数基本不变，但计算量小很多。
    """
    from PIL import Image

    with Image.open(path) as src:
        img = src.convert("L")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    width, height = img.size
    if min(width, height) < 64:
        return 0.0
    stamp = _build_stamp(min(width, height))
    alpha = list(stamp.getdata())
    stamp_w, stamp_h = stamp.size
    spots = _positions(width, height, stamp)
    if not spots:
        return 0.0

    corrs = []
    for (x, y) in spots:
        pixels = list(img.crop((x, y, x + stamp_w, y + stamp_h)).getdata())
        mean = sum(pixels) / len(pixels)
        tone = 248 if mean < 128 else 28
        resid = [p - mean for p in pixels]
        expect = [(a / 255.0) * (tone - mean) for a in alpha]
        num = sum(r * e for r, e in zip(resid, expect))
        dr = sum(r * r for r in resid) ** 0.5
        de = sum(e * e for e in expect) ** 0.5
        if dr and de:
            corrs.append(num / (dr * de))
    return (sum(corrs) / len(corrs)) if corrs else 0.0


def looks_watermarked(path: Path | str) -> bool:
    try:
        return watermark_correlation(path) > CORR_WATERMARKED
    except Exception:  # noqa: BLE001
        # 检测失败不能阻断上传：宁可放过，也不能因为文件格式怪就拒收
        return False
