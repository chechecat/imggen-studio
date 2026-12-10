"""A：管理员能看到所有人的任务，但必须分得清是谁的。
B：能看不等于能删——删别人的作品需要显式确认，并留审计。

背景：实测发现管理员打开「生成记录」看到 1107 张所有人的图混在一起，
返回体没有 owner 字段，完全分不清归属；同时 `POST /api/history/delete`
和查看共用同一把钥匙，误点就可能硬删别人的作品（unlink，不可恢复）。
"""
import pytest

import app as studio
from user_system import SESSION_COOKIE, UserStore

PW = "Field-Note-7q4v"


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = UserStore(tmp_path / "u.db")
    store.init_db()
    admin = store.create_user("adm@example.invalid", PW, "A", role="admin", status="active")
    alice = store.create_user("alice@example.invalid", PW, "Al", status="active")
    bob = store.create_user("bob@example.invalid", PW, "Bo", status="active")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()

    monkeypatch.setattr(studio, "USER_STORE", store)
    monkeypatch.setattr(studio, "OUT_DIR", out_dir)
    monkeypatch.setattr(studio, "OUT_THUMB_DIR", thumbs)
    monkeypatch.setattr(studio, "_OWNER_LABEL_CACHE", {})
    monkeypatch.setattr(studio, "_save_jobs", lambda *a, **k: None)

    jobs = {}
    monkeypatch.setattr(studio, "JOBS", jobs)

    def add_job(owner, jid, fname="00.png"):
        d = out_dir / jid
        d.mkdir(parents=True, exist_ok=True)
        (d / fname).write_bytes(b"x")
        jobs[jid] = {
            "id": jid, "owner_id": owner["id"], "status": "done",
            "total": 1, "done": 1, "failed": 0, "created": "2026-12-10T10:00:00",
            "route": "edit", "mode": "edit", "params": {}, "meta": {},
            "items": [{"status": "done", "file": f"{jid}/{fname}"}],
        }
        return f"{jid}/{fname}"

    client = studio.app.test_client()

    def as_user(u):
        token, _ = store.create_session(u["id"], "127.0.0.1", "t")
        client.set_cookie(SESSION_COOKIE, token)
        return client

    return store, admin, alice, bob, jobs, add_job, as_user, client, out_dir


# ---------- A：归属标识 ----------

def test_admin_job_list_carries_owner_label(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, _ = env
    add_job(alice, "jobA")
    add_job(bob, "jobB")
    as_user(admin)
    rows = client.get("/api/jobs").get_json()
    assert len(rows) == 2
    for r in rows:
        assert "owner" in r, "必须带归属标识"
        assert r["owner"], "归属不能是空串"
        assert r["is_mine"] is False, "别人的任务应标为 is_mine=False"
    owners = {r["owner"] for r in rows}
    assert any("alice" in o for o in owners)
    assert any("bob" in o for o in owners)


def test_own_jobs_marked_is_mine(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, _ = env
    add_job(alice, "jobA")
    as_user(alice)
    rows = client.get("/api/jobs").get_json()
    assert len(rows) == 1
    assert rows[0]["is_mine"] is True
    assert "alice" in rows[0]["owner"]


def test_plain_user_still_sees_only_own(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, _ = env
    add_job(alice, "jobA")
    add_job(bob, "jobB")
    as_user(alice)
    rows = client.get("/api/jobs").get_json()
    assert len(rows) == 1
    assert rows[0]["id"] == "jobA"


def test_owner_label_is_cached(env, monkeypatch):
    """上千条任务不能每条都查库。重复调用应命中缓存。"""
    store, admin, alice, bob, jobs, add_job, as_user, client, _ = env
    calls = {"n": 0}
    real = store.get_user

    def counting(uid):
        calls["n"] += 1
        return real(uid)

    monkeypatch.setattr(store, "get_user", counting)
    a = studio._owner_label(alice["id"])
    b = studio._owner_label(alice["id"])
    c = studio._owner_label(alice["id"])
    assert a == b == c
    assert calls["n"] == 1, "重复查询应走缓存，实际查了 %d 次" % calls["n"]


# ---------- B：删除门禁 ----------

def test_admin_cannot_delete_other_without_confirm(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(alice, "jobA")
    as_user(admin)
    r = client.post("/api/history/delete", json={"job_id": "jobA", "file": rel})
    assert r.status_code == 409, "删别人的图必须先确认"
    body = r.get_json()
    assert body.get("needs_confirm") is True
    assert "alice" in (body.get("owner") or "")
    assert (out_dir / rel).is_file(), "未确认时不能真删"


def test_admin_can_delete_other_with_confirm(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(alice, "jobA")
    as_user(admin)
    r = client.post("/api/history/delete",
                    json={"job_id": "jobA", "file": rel, "confirm_other": True})
    assert r.status_code == 200
    assert not (out_dir / rel).exists(), "确认后应真的删掉"


def test_delete_other_writes_audit(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(alice, "jobA")
    as_user(admin)
    client.post("/api/history/delete",
                json={"job_id": "jobA", "file": rel, "confirm_other": True})
    with store.connect() as con:
        rows = con.execute(
            "SELECT action, detail FROM audit_log WHERE action='history.delete_other'"
        ).fetchall()
    assert rows, "删别人的作品必须留审计"
    assert "jobA" in rows[0]["detail"]


def test_own_delete_needs_no_confirm(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(alice, "jobA")
    as_user(alice)
    r = client.post("/api/history/delete", json={"job_id": "jobA", "file": rel})
    assert r.status_code == 200, "自己的图不需要额外确认"
    assert not (out_dir / rel).exists()


def test_plain_user_cannot_delete_other_at_all(env):
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(alice, "jobA")
    as_user(bob)
    r = client.post("/api/history/delete",
                    json={"job_id": "jobA", "file": rel, "confirm_other": True})
    assert r.status_code == 404, "普通用户即使带 confirm 也不能删别人的"
    assert (out_dir / rel).is_file()


def test_confirm_flag_does_not_bypass_ownership_for_plain_user(env):
    """确认标记不能变成越权开关。"""
    store, admin, alice, bob, jobs, add_job, as_user, client, out_dir = env
    rel = add_job(admin, "jobAdm")
    as_user(alice)
    r = client.post("/api/history/delete",
                    json={"job_id": "jobAdm", "file": rel, "confirm_other": True})
    assert r.status_code == 404
    assert (out_dir / rel).is_file()
