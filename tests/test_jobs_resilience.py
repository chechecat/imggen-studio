"""三个防回归点，都来自今天真实踩过的坑。

1. IMGGEN_NO_JOB_PERSIST=1 必须真的拦住落盘。
   事故：一个诊断脚本 import app.py 后清空 JOBS、塞入假任务，
   退出时 atexit 把「它自己内存里的 JOBS」写回磁盘，1094 条真实任务
   被覆盖成 1 条，整个历史页 500。离线脚本必须能关掉这条写路径。

2. 一条缺字段的脏任务不能让 /api/jobs 500。
   事故：脏任务没有 created，sorted(..., key=lambda x: x["created"])
   抛 KeyError，所有人的历史/队列都打不开。

3. 加载时应该丢掉脏记录，而不是把它带进内存继续埋雷。
"""
import json

import pytest

import app as studio
from user_system import SESSION_COOKIE, UserStore

PW = "Harbor-Quill-82"


# ---------- 1. 落盘开关 ----------

def test_persist_guard_blocks_writing(tmp_path, monkeypatch):
    hot_file = tmp_path / "jobs.json"
    archive_file = tmp_path / "jobs-archive.json"
    monkeypatch.setattr(studio, "JOBS_FILE", hot_file)
    monkeypatch.setattr(studio, "JOBS_ARCHIVE_FILE", archive_file)
    monkeypatch.setitem(studio._JOBS_ARCHIVE_STATE, "ids", None)

    jobs = {
        "x": {"id": "x", "status": "done", "total": 1, "done": 1, "failed": 0,
              "items": [], "created": "2026-12-10T11:30:00"},
    }
    monkeypatch.setattr(studio, "JOBS", jobs)

    monkeypatch.setenv("IMGGEN_NO_JOB_PERSIST", "1")
    studio._flush_jobs()
    assert not hot_file.exists(), "带守卫时不该写热文件"
    assert not archive_file.exists(), "带守卫时也不该写冷文件"

    monkeypatch.delenv("IMGGEN_NO_JOB_PERSIST", raising=False)
    studio._flush_jobs()
    # 任务落在热或冷哪一边取决于窗口判断，两边都查一遍
    written = {}
    for f in (hot_file, archive_file):
        if f.exists():
            written.update(json.loads(f.read_text()))
    assert "x" in written, "去掉守卫后应该正常写盘"


# ---------- 2. 排序不能因脏数据崩 ----------

def test_jobs_endpoint_tolerates_missing_created(tmp_path, monkeypatch):
    store = UserStore(tmp_path / "u.db")
    store.init_db()
    admin = store.create_user("adm@example.invalid", PW, "A", role="admin", status="active")
    monkeypatch.setattr(studio, "USER_STORE", store)

    jobs = {
        "dirty-1": {"id": "dirty-1", "owner_id": admin["id"], "status": "done",
                    "total": 1, "done": 1, "failed": 0, "items": []},   # 没有 created
        "good-1": {"id": "good-1", "owner_id": admin["id"], "status": "done",
                   "total": 1, "done": 1, "failed": 0, "items": [],
                   "created": "2026-12-10T11:00:00"},
    }
    monkeypatch.setattr(studio, "JOBS", jobs)

    token, _ = store.create_session(admin["id"], "127.0.0.1", "test")
    client = studio.app.test_client()
    client.set_cookie(SESSION_COOKIE, token)

    r = client.get("/api/jobs")
    assert r.status_code == 200, "缺 created 的任务不能把整个列表打成 500"
    body = r.get_json()
    assert len(body) == 2
    # 有 created 的排前面，脏数据垫底而不是报错
    assert body[0]["created"] == "2026-12-10T11:00:00"


# ---------- 3. 加载时修补脏记录（不丢数据） ----------

def test_load_jobs_repairs_malformed_instead_of_dropping(tmp_path, monkeypatch):
    archive = tmp_path / "jobs-archive.json"
    hot = tmp_path / "jobs.json"
    malformed = {"bad": {"id": "bad", "status": "done"}}      # 缺 items/total/done/failed/created
    ok = {"ok": {"id": "ok", "status": "done", "total": 1, "done": 1, "failed": 0,
                 "items": [{"idx": 0, "status": "done"}], "created": "2026-12-10T11:00:00"}}
    archive.write_text(json.dumps({**malformed, **ok}))
    hot.write_text("{}")

    monkeypatch.setattr(studio, "JOBS_ARCHIVE_FILE", archive)
    monkeypatch.setattr(studio, "JOBS_FILE", hot)
    monkeypatch.setattr(studio, "OUT_DIR", tmp_path / "out")
    monkeypatch.setenv("IMGGEN_NO_JOB_PERSIST", "1")
    jobs = {}
    monkeypatch.setattr(studio, "JOBS", jobs)
    monkeypatch.setattr(studio, "_default_owner_id", lambda: None)

    studio._load_jobs()
    assert "ok" in jobs, "合法任务必须保留"
    # 脏记录要留下来并补齐字段，而不是消失 —— 丢掉等于用户永远看不到那条历史
    assert "bad" in jobs, "脏记录应该修补而不是丢掉"
    assert jobs["bad"]["items"] == []
    assert jobs["bad"]["total"] == 0
    assert jobs["bad"]["created"] == ""
