import hashlib
import io

import pytest
from flask import g
from PIL import Image, ImageChops, ImageOps

import app as studio
from user_system import SESSION_COOKIE, UserStore


@pytest.fixture
def saved_output(tmp_path, monkeypatch):
    store = UserStore(tmp_path / "users.sqlite3")
    store.init_db()
    owner = store.create_user("owner@example.invalid", "Harbor-Quill-82", "Owner", status="active")
    # 去水印已改为会员权益（app.py 的 out_file 会 403 拦非会员），
    # 这个 fixture 测的是水印绘制本身，所以把 owner 设为会员。
    store.set_member(owner["id"], True)
    other = store.create_user("other@example.invalid", "Jasper-Lint-64", "Other", status="active")
    output_dir = tmp_path / "out"
    thumb_dir = tmp_path / "thumbs"
    relative = "generated/00.png"
    original = output_dir / relative
    original.parent.mkdir(parents=True)
    thumb_dir.mkdir()
    image = Image.new("RGBA", (640, 640), (40, 40, 40, 215))
    image.paste((220, 220, 220, 215), (320, 0, 640, 640))
    image.save(original)
    old_cache = thumb_dir / (hashlib.sha1(relative.encode()).hexdigest() + ".webp")
    Image.new("RGB", (10, 10)).save(old_cache)
    monkeypatch.setattr(studio, "USER_STORE", store)
    monkeypatch.setattr(studio, "OUT_DIR", output_dir)
    monkeypatch.setattr(studio, "OUT_THUMB_DIR", thumb_dir)
    monkeypatch.setattr(studio, "JOBS", {"generated": {"owner_id": owner["id"], "items": [
        {"status": "done", "file": relative},
    ]}})
    client = studio.app.test_client()
    token, _ = store.create_session(owner["id"], "", "")
    client.set_cookie(SESSION_COOKIE, token)
    return client, store, owner, other, relative, original


def test_output_and_thumbnail_are_watermarked_without_overwriting_original(saved_output):
    client, _, _, _, relative, original = saved_output
    source_bytes = original.read_bytes()
    response = client.get("/out/" + relative)
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.cache_control.private
    with Image.open(io.BytesIO(response.data)) as result, Image.open(original) as source:
        assert result.size == source.size
        assert ImageChops.difference(result.getchannel("A"), source.getchannel("A")).getbbox() is None
        differences = ImageChops.difference(result.convert("RGB"), source.convert("RGB"))
        for x in (0, 320):
            for y in (0, 320):
                assert differences.crop((x, y, x + 320, y + 320)).getbbox() is not None
    assert client.get("/out/" + relative, headers={"If-None-Match": response.headers["ETag"]}).status_code == 304
    preview = client.get("/out/" + relative, query_string={"preview": "original"})
    assert preview.status_code == 200 and preview.cache_control.private
    assert preview.data == source_bytes and preview.headers["ETag"] != response.headers["ETag"]
    thumb = client.get("/api/out_thumb", query_string={"file": relative})
    assert thumb.status_code == 200
    assert thumb.cache_control.private
    with Image.open(io.BytesIO(thumb.data)) as resized, Image.open(original) as source:
        assert resized.size == (320, 320)
        baseline = ImageOps.exif_transpose(source)
        baseline.thumbnail((320, 320), Image.Resampling.LANCZOS)
        encoded = io.BytesIO()
        baseline.save(encoded, "WEBP", quality=85)
        with Image.open(encoded) as plain:
            delta = ImageChops.difference(resized.convert("L"), plain.convert("L"))
            assert sum(delta.histogram()[25:]) > 250
    assert original.read_bytes() == source_bytes


def test_reusing_output_as_first_frame_stages_original_and_checks_ownership(saved_output, tmp_path):
    client, store, owner, other, relative, original = saved_output
    with studio.app.test_request_context():
        g.user = owner
        staged = studio._stage_output_first_frame(relative, tmp_path)
        with open(staged, "rb") as stream:
            assert stream.read() == original.read_bytes()
        g.user = other
        with pytest.raises(ValueError, match="首帧图片不存在"):
            studio._stage_output_first_frame(relative, tmp_path)
    token, _ = store.create_session(other["id"], "", "")
    client.set_cookie(SESSION_COOKIE, token)
    assert client.get("/out/" + relative).status_code == 404
    assert client.get("/out/" + relative, query_string={"preview": "original"}).status_code == 404
    assert client.get("/api/out_thumb", query_string={"file": relative}).status_code == 404
