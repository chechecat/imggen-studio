"""水印检测的单元测试。

要证明两件事：
1. 干净图不会被误判（假阳性会让每次上传都弹警告，用户很快就无视它）
2. 带本站水印的图一定能被检出（假阴性等于这道提示不存在）

同时验证「检测器与 add_watermark 用的是同一套网格参数」——
如果参数漂移，线上检测会整体失效而测试仍然绿，所以这里直接调 add_watermark 造样本。
"""
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watermark import add_watermark  # noqa: E402
from watermark_detect import (  # noqa: E402
    CORR_WATERMARKED,
    looks_watermarked,
    watermark_correlation,
)


def _textured(width, height, seed=0):
    """造一张有结构但不含周期性水印的图：渐变 + 随机色块。"""
    import random

    rnd = random.Random(seed)
    im = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(im)
    for y in range(height):
        v = int(40 + 180 * y / max(1, height - 1))
        draw.line([(0, y), (width, y)], fill=(v, min(255, v + 20), max(0, v - 20)))
    for _ in range(120):
        x0 = rnd.randrange(width)
        y0 = rnd.randrange(height)
        x1 = min(width, x0 + rnd.randrange(10, width // 3 + 11))
        y1 = min(height, y0 + rnd.randrange(10, height // 3 + 11))
        draw.rectangle([x0, y0, x1, y1], fill=(
            rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    return im


@pytest.fixture
def clean_image(tmp_path):
    p = tmp_path / "clean.png"
    _textured(704, 1504, seed=1).save(p)
    return p


@pytest.fixture
def watermarked_image(tmp_path):
    """用生产代码 add_watermark 给自己加水印，保证网格参数完全一致。"""
    p = tmp_path / "marked.png"
    add_watermark(_textured(704, 1504, seed=2)).save(p)
    return p


def test_clean_image_is_not_flagged(clean_image):
    corr = watermark_correlation(clean_image)
    assert corr < CORR_WATERMARKED, "干净图被误判成带水印：corr=%s" % corr
    assert looks_watermarked(clean_image) is False


def test_watermarked_image_is_flagged(watermarked_image):
    corr = watermark_correlation(watermarked_image)
    assert corr > CORR_WATERMARKED, "带水印的图没被检出：corr=%s" % corr
    assert looks_watermarked(watermarked_image) is True


def test_watermark_survives_jpeg_recompression(tmp_path):
    """用户回传的图多半被转过格式/降过质量，检测不能因此失效。"""
    src = tmp_path / "marked.jpg"
    add_watermark(_textured(704, 1504, seed=3)).save(src, "JPEG", quality=82)
    assert looks_watermarked(src) is True


def test_detection_survives_downscale(tmp_path):
    """大图会被缩到 max_side 再检测，结论不能变。"""
    big = add_watermark(_textured(1408, 3008, seed=4))
    p = tmp_path / "big.png"
    big.save(p)
    assert watermark_correlation(p) > CORR_WATERMARKED


def test_unreadable_file_fails_open(tmp_path):
    """坏文件不能让上传接口 500 —— 检测失败就当没水印。"""
    p = tmp_path / "broken.png"
    p.write_bytes(b"not an image")
    assert looks_watermarked(p) is False
