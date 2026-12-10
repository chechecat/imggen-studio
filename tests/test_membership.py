"""会员权益：去除水印。

关键点是**服务端**校验。之前的实现里 `?preview=original` 对任何登录用户
都直接返回无印原件 —— 前端藏按钮完全拦不住改 URL。这里的测试就是钉住
这条服务端门禁，同时确认会员/管理员不被误伤。
"""
import hashlib

import pytest
from PIL import Image

import app as studio
from user_system import SESSION_COOKIE, UserStore, can_remove_watermark

PW = "Harbor-Quill-82"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = UserStore(tmp_path / "users.sqlite3")
    store.init_db()
    plain = store.create_user("plain@example.invalid", PW, "P", status="active")
    member = store.create_user("member@example.invalid", PW, "M", status="active")
    store.set_member(member["id"], True)
    admin = store.create_user("root@example.invalid", PW, "A", role="admin", status="active")

    out_dir = tmp_path / "out"
    thumb_dir = tmp_path / "thumbs"
    relative = "job/00.png"
    target = out_dir / relative
    target.parent.mkdir(parents=True)
    thumb_dir.mkdir()
    Image.new("RGB", (64, 64), (90, 90, 90)).save(target)

    monkeypatch.setattr(studio, "USER_STORE", store)
    monkeypatch.setattr(studio, "OUT_DIR", out_dir)
    monkeypatch.setattr(studio, "OUT_THUMB_DIR", thumb_dir)

    def make_job(owner):
        job_id = f"job{owner['id']}"
        monkeypatch.setitem(studio.JOBS, job_id, {
            "owner_id": owner["id"],
            "items": [{"status": "done", "file": f"{job_id}/00.png"}],
        })
        (out_dir / job_id).mkdir(exist_ok=True)
        Image.new("RGB", (64, 64), (90, 90, 90)).save(out_dir / job_id / "00.png")
        return f"{job_id}/00.png"

    client = studio.app.test_client()

    def as_user(user):
        token, _ = store.create_session(user["id"], "", "")
        client.set_cookie(SESSION_COOKIE, token)
        return client

    return client, store, plain, member, admin, make_job, as_user, target


# ---------- 纯函数 ----------

def test_can_remove_watermark_matrix(setup):
    _, store, plain, member, admin, *_ = setup
    # set_member 之后必须重读：传进来的 dict 是写入前的快照
    plain = store.get_user(plain["id"])
    member = store.get_user(member["id"])
    admin = store.get_user(admin["id"])
    assert can_remove_watermark(plain) is False
    assert can_remove_watermark(member) is True
    assert can_remove_watermark(admin) is True
    assert can_remove_watermark(None) is False


# ---------- 路由门禁 ----------

def test_non_member_gets_403_for_original(setup):
    client, store, plain, member, admin, make_job, as_user, target = setup
    rel = make_job(plain)
    as_user(plain)
    r = client.get("/out/" + rel, query_string={"preview": "original"})
    assert r.status_code == 403, "非会员不能拿到无印原件"
    assert "会员" in r.get_json()["error"]
    # 带水印版本仍然可用
    assert client.get("/out/" + rel).status_code == 200


def test_member_gets_original_bytes(setup):
    client, store, plain, member, admin, make_job, as_user, target = setup
    rel = make_job(member)
    as_user(member)
    r = client.get("/out/" + rel, query_string={"preview": "original"})
    assert r.status_code == 200
    assert r.data == (studio.OUT_DIR / rel).read_bytes()


def test_admin_gets_original_bytes(setup):
    client, store, plain, member, admin, make_job, as_user, target = setup
    rel = make_job(admin)
    as_user(admin)
    assert client.get("/out/" + rel, query_string={"preview": "original"}).status_code == 200


def test_losing_membership_closes_the_door(setup):
    """会员被取消后，同一 URL 立刻失效（不留缓存后门）。"""
    client, store, plain, member, admin, make_job, as_user, target = setup
    rel = make_job(member)
    as_user(member)
    assert client.get("/out/" + rel, query_string={"preview": "original"}).status_code == 200
    store.set_member(member["id"], False)
    assert client.get("/out/" + rel, query_string={"preview": "original"}).status_code == 403


def test_other_user_still_404_even_if_member(setup):
    """会员身份不能越权读别人的任务：404 优先于权限判断。"""
    client, store, plain, member, admin, make_job, as_user, target = setup
    rel = make_job(plain)
    as_user(member)
    assert client.get("/out/" + rel, query_string={"preview": "original"}).status_code == 404


# ---------- 数据库层 ----------

def test_member_flag_survives_reload(tmp_path):
    store = UserStore(tmp_path / "u.db")
    store.init_db()
    u = store.create_user("m@example.invalid", PW, "M", status="active")
    store.set_member(u["id"], True)
    assert store.get_user(u["id"])["is_member"] == 1
    # 重开一次确认落盘（不是内存态）
    again = UserStore(tmp_path / "u.db")
    again.init_db()
    assert again.get_user(u["id"])["is_member"] == 1


def test_public_user_normalizes_member_to_bool(tmp_path):
    store = UserStore(tmp_path / "u.db")
    store.init_db()
    u = store.create_user("m@example.invalid", PW, "M", status="active")
    store.set_member(u["id"], True)
    from user_system import _public_user
    pub = _public_user(store.get_user(u["id"]))
    assert pub["is_member"] is True, "前端按布尔判断，不能给 0/1"
    assert pub["adult_access"] is False
