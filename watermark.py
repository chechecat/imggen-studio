from pathlib import Path


WATERMARK_VERSION = "ai-grid-v2"
STILL_IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
_FONT = Path(__file__).with_name("assets") / "watermark-sans.ttf"
_LABEL = "AI 生成"


def add_watermark(source, *, thumbnail=False):
    """Make a display copy with a subtle, full-frame AI label."""
    from PIL import Image, ImageDraw, ImageFont, ImageStat

    result = source.convert("RGB")
    width, height = result.size
    short_edge = min(width, height)
    font_scale = 0.042 if thumbnail else 0.029
    opacity = 64 if thumbnail else 45
    font = ImageFont.truetype(str(_FONT), max(8, round(short_edge * font_scale)))
    left, top, right, bottom = font.getbbox(_LABEL)
    stamp = Image.new("L", (right - left + 4, bottom - top + 4))
    ImageDraw.Draw(stamp).text((2 - left, 2 - top), _LABEL, font=font, fill=opacity)
    stamp = stamp.rotate(25, resample=Image.Resampling.BICUBIC, expand=True)

    row_gap = max(stamp.height + 4, round(short_edge * 0.25))
    col_gap = max(stamp.width + 4, round(short_edge * 0.25))
    for row, center_y in enumerate(range(row_gap // 2, height, row_gap)):
        offset = col_gap // 2 if row % 2 else 0
        for center_x in range(col_gap // 2 + offset, width, col_gap):
            x = center_x - stamp.width // 2
            y = center_y - stamp.height // 2
            box = (max(0, x), max(0, y), min(width, x + stamp.width), min(height, y + stamp.height))
            brightness = ImageStat.Stat(result.crop(box).convert("L")).mean[0]
            tone = 248 if brightness < 128 else 28
            result.paste((tone, tone, tone), (x, y), stamp)

    if "A" in source.getbands() or "transparency" in source.info:
        result.putalpha(source.convert("RGBA").getchannel("A"))
        result.info.pop("transparency", None)
    return result
