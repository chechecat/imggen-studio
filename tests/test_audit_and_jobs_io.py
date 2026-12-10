"""操作审计 + jobs.json 合并写入。

审计：
- 管理员对用户的每个变更动作都要留痕（谁、何时、对谁、从哪个 IP）；
- 审计失败不能连带业务失败，但必须写 stderr；
- 表要有上限，否则只增不减会拖慢写入。

jobs.json 合并写入：
- _save_jobs() 不再同步落盘，改为标记 + 2 秒合并；
- force=True 时必须立刻落盘（退出、关键路径）。
"""
import json
import time

import pytest
from flask import Flask

import user_system as us

GOOD = "Field-Note-7q4v"


@pytest.fixture
def store(tmp_path):
    s = us.UserStore(tmp_path / "app.db")
    s.init_db()
    return s


@pytest.fixture
def client(store):
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    app.register_blueprint(us.create_admin_blueprint(store))
    return app.test_client()


def admin_login(client, store, email="audit-admin@example.invalid"):
    store.create_user(email, GOOD, "A", role="admin", status="active")
    client.post("/api/auth/login", json={"email": email, "password": GOOD})
    return client.get("/api/auth/me").get_json()["csrf"]


# ---------- 审计 ----------

def test_audit_write_and_read(store):
    actor = store.create_user("a@example.invalid", GOOD, "A", role="admin", status="active")
    store.audit(actor, "user.block", "abc123 (x@y.z)", "reason=test", "203.0.113.7")
    rows = store.list_audit(10)
    assert len(rows) == 1
    row = rows[0]
    assert row["action"] == "user.block"
    assert row["actor_email"] == "a@example.invalid"
    assert row["target"] == "abc123 (x@y.z)"
    assert row["ip"] == "203.0.113.7"


def test_audit_never_raises_on_bad_actor(store):
    """actor 是 None / 缺字段时不能把业务打挂。"""
    store.audit(None, "x.y")
    store.audit({}, "x.y")
    store.audit({"id": 1}, "x.y")
    assert len(store.list_audit(10)) == 3


def test_audit_truncates_long_fields(store):
    store.audit({"id": 1, "email": "e" * 500}, "a" * 200, "t" * 500, "d" * 900, "i" * 500)
    row = store.list_audit(1)[0]
    assert len(row["action"]) <= 64
    assert len(row["target"]) <= 120
    assert len(row["detail"]) <= 400
    assert len(row["ip"]) <= 64


def test_audit_keeps_only_recent(store, monkeypatch):
    monkeypatch.setattr(us, "AUDIT_KEEP", 5)
    for i in range(12):
        store.audit({"id": 1, "email": "a@b.c"}, "t.test", str(i))
    rows = store.list_audit(100)
    assert len(rows) <= 5
    # 留下的是最新的
    assert rows[0]["target"] == "11"


def test_list_audit_filters_by_action(store):
    store.audit({"id": 1, "email": "a@b.c"}, "user.block")
    store.audit({"id": 1, "email": "a@b.c"}, "user.approve")
    store.audit({"id": 1, "email": "a@b.c"}, "user.block")
    assert len(store.list_audit(10, "user.block")) == 2


def test_login_failure_is_audited(client, store):
    store.create_user("lf@example.invalid", GOOD, "L", status="active")
    client.post("/api/auth/login", json={"email": "lf@example.invalid", "password": "Wrong-Pass-1x"})
    actions = [r["action"] for r in store.list_audit(10)]
    assert "auth.login_fail" in actions


def test_login_success_is_audited(client, store):
    store.create_user("ls@example.invalid", GOOD, "L", status="active")
    client.post("/api/auth/login", json={"email": "ls@example.invalid", "password": GOOD})
    rows = store.list_audit(10, "auth.login")
    assert rows and rows[0]["actor_email"] == "ls@example.invalid"


def test_admin_actions_all_audited(client, store):
    csrf = admin_login(client, store)
    u = store.create_user("tgt@example.invalid", GOOD, "T", status="pending")
    headers = {"X-CSRF-Token": csrf}
    client.post(f"/api/admin/users/{u['uid']}/approve", headers=headers)
    client.post(f"/api/admin/users/{u['uid']}/credits", json={"delta": 5}, headers=headers)
    client.post(f"/api/admin/users/{u['uid']}/adult", json={"allowed": True}, headers=headers)
    client.post(f"/api/admin/users/{u['uid']}/storage-quota", json={"quota_mb": 100},
                headers=headers)
    client.post(f"/api/admin/users/{u['uid']}/force-logout", headers=headers)
    client.post(f"/api/admin/users/{u['uid']}/block", headers=headers)
    actions = {r["action"] for r in store.list_audit(50)}
    for expected in ("user.approve", "user.credits", "user.adult",
                     "user.quota", "user.force_logout", "user.block"):
        assert expected in actions, expected


def test_audit_endpoint_admin_only(client, store):
    csrf = admin_login(client, store, "a2@example.invalid")
    assert client.get("/api/admin/audit").status_code == 200
    store.create_user("nobody@example.invalid", GOOD, "N", status="active")
    client.post("/api/auth/login", json={"email": "nobody@example.invalid", "password": GOOD})
    assert client.get("/api/admin/audit").status_code == 403


def test_audit_endpoint_limit_clamped(client, store):
    csrf = admin_login(client, store, "a3@example.invalid")
    for i in range(20):
        store.audit({"id": 1, "email": "a@b.c"}, "t.test", str(i))
    r = client.get("/api/admin/audit?limit=99999")
    assert r.status_code == 200
    assert len(r.get_json()["logs"]) <= 1000


# ---------- jobs.json 合并写入 ----------

@pytest.fixture
def studio(tmp_path, monkeypatch):
    import app as studio_mod
    monkeypatch.setattr(studio_mod, "JOBS_FILE", tmp_path / "jobs.json")
    monkeypatch.setattr(studio_mod, "JOBS", {})
    return studio_mod


def test_save_jobs_is_deferred(studio):
    studio.JOBS["a"] = {"id": "a", "created": "2026-01-01T00:00:00", "total": 1,
                        "done": 0, "failed": 0, "status": "queued", "items": []}
    studio._save_jobs()
    # 还没到 2 秒，文件不应出现
    assert not studio.JOBS_FILE.exists()
    assert studio._JOBS_PENDING["dirty"] is True


def test_force_flush_writes_immediately(studio):
    studio.JOBS["b"] = {"id": "b", "created": "2026-01-01T00:00:00", "total": 1,
                        "done": 0, "failed": 0, "status": "queued", "items": []}
    studio._save_jobs(force=True)
    assert studio.JOBS_FILE.exists()
    data = json.loads(studio.JOBS_FILE.read_text(encoding="utf-8"))
    assert "b" in data


def test_delayed_flush_eventually_writes(studio):
    studio.JOBS["c"] = {"id": "c", "created": "2026-01-01T00:00:00", "total": 1,
                        "done": 0, "failed": 0, "status": "queued", "items": []}
    studio._save_jobs()
    deadline = time.time() + 6
    while time.time() < deadline and not studio.JOBS_FILE.exists():
        time.sleep(0.1)
    assert studio.JOBS_FILE.exists()
    assert "c" in json.loads(studio.JOBS_FILE.read_text(encoding="utf-8"))


def test_repeated_saves_coalesce(studio):
    """多次 _save_jobs 只应排一个定时器。"""
    studio.JOBS["d"] = {"id": "d", "created": "2026-01-01T00:00:00", "total": 1,
                        "done": 0, "failed": 0, "status": "queued", "items": []}
    for _ in range(10):
        studio._save_jobs()
    timer = studio._JOBS_PENDING["timer"]
    assert timer is not None
    assert studio._JOBS_PENDING["dirty"] is True
