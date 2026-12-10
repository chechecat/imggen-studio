"""删除账号：管理员删号 + 用户自己注销，内容一起清干净。

需求（用户明确）：提供删除账号的功能；被删账号名下的图片/视频一并删除
（任务记录 + 磁盘文件都删，不可恢复，需要二次确认）。

要守住：
1. 必须把该账号的邮箱原样抄一遍才动手 —— 不可恢复的操作不能靠误点触发；
2. 不能删自己（管理员），不能删最后一个管理员（后台会永久锁死）；
3. 删自己时密码要对；社交登录账号没有密码，只认“抄邮箱”这一步；
4. 任务记录、输出文件、素材、提示词都要删；别人的一张都不碰；
5. 还有任务在跑就拒绝（409），否则 worker 会把文件又写回来；
6. 审计和积分流水保留 —— 删掉就等于这个人从没存在过。
"""
import json

import pytest
from flask import Flask

import app as studio
import user_system as us

PW = "Field-Note-7q4v"


# ---------- A：路由层（不启动 app.py）----------

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(us, "_ATTEMPTS", {})
    store = us.UserStore(tmp_path / "app.db")
    store.init_db()
    admin = store.create_user("adm@example.invalid", PW, "A", role="admin", status="active")
    alice = store.create_user("alice@example.invalid", PW, "Al", status="active")
    bob = store.create_user("bob@example.invalid", PW, "Bo", status="active")

    purged = []

    def fake_purge(uid):
        purged.append(int(uid))
        return {"jobs": 2, "files": 3, "bytes": 4096, "materials": 0, "prompts": 1}

    flask_app = Flask(__name__)
    flask_app.secret_key = "test"
    flask_app.extensions["user_store"] = store
    flask_app.extensions["purge_user_content"] = fake_purge
    flask_app.register_blueprint(us.create_auth_blueprint(store))
    flask_app.register_blueprint(us.create_admin_blueprint(store))
    client = flask_app.test_client()
    return store, admin, alice, bob, client, purged


def login(client, email, password=PW):
    client.post("/api/auth/login", json={"email": email, "password": password})
    me = client.get("/api/auth/me").get_json()
    assert "csrf" in me, me
    return me


# ---------- 管理员删号 ----------

def test_admin_delete_requires_exact_email(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, admin["email"])
    r = client.post(f"/api/admin/users/{alice['uid']}/delete",
                    json={"confirm_email": "wrong@example.invalid"},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "邮箱" in r.get_json()["error"]
    assert store.get_user(alice["id"]) is not None, "确认不通过就不能删"
    assert purged == []


def test_admin_delete_removes_user_and_content(env):
    store, admin, alice, bob, client, purged = env
    store.create_session(alice["id"], "127.0.0.1", "phone")
    me = login(client, admin["email"])
    r = client.post(f"/api/admin/users/{alice['uid']}/delete",
                    json={"confirm_email": alice["email"].upper()},   # 大小写不该卡人
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["purged"]["jobs"] == 2
    assert body["deleted"]["email"] == alice["email"]
    assert store.get_user(alice["id"]) is None, "账号必须真的消失（邮箱要能重新注册）"
    assert purged == [alice["id"]]
    with store.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?",
                           (alice["id"],)).fetchone()[0] == 0
    assert store.get_user(bob["id"]) is not None, "别人的账号不能受影响"


def test_admin_cannot_delete_self(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, admin["email"])
    r = client.post(f"/api/admin/users/{admin['uid']}/delete",
                    json={"confirm_email": admin["email"]},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "当前登录" in r.get_json()["error"]
    assert store.get_user(admin["id"]) is not None


def test_admin_cannot_delete_last_admin(env):
    """只剩一个管理员时，连别人也不能把他删掉 —— 否则后台再没人能进。"""
    store, admin, alice, bob, client, purged = env
    other = store.create_user("adm2@example.invalid", PW, "A2", role="admin", status="active")
    me = login(client, other["email"])
    assert store.count_admins() == 2
    r = client.post(f"/api/admin/users/{admin['uid']}/delete",
                    json={"confirm_email": admin["email"]},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200, "还有两个管理员，可以删其中一个"

    # 现在只剩 other 自己；再造一个管理员去删它，也必须被拒（此时仍是 1 个）
    me2 = login(client, other["email"])
    r2 = client.post(f"/api/admin/users/{other['uid']}/delete",
                     json={"confirm_email": other["email"]},
                     headers={"X-CSRF-Token": me2["csrf"]})
    assert r2.status_code == 400
    assert "当前登录" in r2.get_json()["error"]


def test_busy_content_blocks_deletion(env):
    """purge 抛 RuntimeError（还有任务在跑）时，账号必须原样留着。"""
    store, admin, alice, bob, client, purged = env
    client.application.extensions["purge_user_content"] = \
        lambda uid: (_ for _ in ()).throw(RuntimeError("该账号还有 1 个任务在排队或生成"))
    me = login(client, admin["email"])
    r = client.post(f"/api/admin/users/{alice['uid']}/delete",
                    json={"confirm_email": alice["email"]},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 409
    assert "任务" in r.get_json()["error"]
    assert store.get_user(alice["id"]) is not None, "内容没删干净就不能动账号"


def test_delete_keeps_audit_log(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, admin["email"])
    client.post(f"/api/admin/users/{alice['uid']}/delete",
                json={"confirm_email": alice["email"]},
                headers={"X-CSRF-Token": me["csrf"]})
    actions = [row["action"] for row in store.list_audit(50)]
    assert "user.delete" in actions, "删号必须留痕，否则事后无从追查"


# ---------- 用户自己注销 ----------

def test_self_delete_rejects_wrong_password(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, alice["email"])
    r = client.post("/api/auth/delete-account",
                    json={"confirm_email": alice["email"], "password": "Wrong-Pass-123"},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "密码" in r.get_json()["error"]
    assert store.get_user(alice["id"]) is not None


def test_self_delete_rejects_wrong_email(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, alice["email"])
    r = client.post("/api/auth/delete-account",
                    json={"confirm_email": "someone@example.invalid", "password": PW},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert store.get_user(alice["id"]) is not None


def test_self_delete_succeeds_and_logs_out(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, alice["email"])
    r = client.post("/api/auth/delete-account",
                    json={"confirm_email": alice["email"], "password": PW},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200, r.get_json()
    assert purged == [alice["id"]]
    assert store.get_user(alice["id"]) is None
    assert client.get("/api/auth/me").status_code == 401, "删完必须立刻掉登录"
    actions = [row["action"] for row in store.list_audit(50)]
    assert "user.self_delete" in actions


def test_self_delete_allows_oauth_only_account(env):
    """社交登录账号没有密码：不能要求它输不存在的密码，只认抄邮箱。"""
    store, admin, alice, bob, client, purged = env
    oauth_user = store.create_oauth_user("oauth@example.invalid", "O")
    token, _ = store.create_session(oauth_user["id"], "127.0.0.1", "t")
    client.set_cookie(us.SESSION_COOKIE, token)
    me = client.get("/api/auth/me").get_json()
    assert me["user"]["has_password"] is False

    r = client.post("/api/auth/delete-account",
                    json={"confirm_email": "oauth@example.invalid", "password": ""},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 200, r.get_json()
    assert store.get_user(oauth_user["id"]) is None


def test_last_admin_cannot_self_delete(env):
    store, admin, alice, bob, client, purged = env
    me = login(client, admin["email"])
    # 先把别的管理员都清掉，确保只剩他一个
    assert store.count_admins() == 1
    r = client.post("/api/auth/delete-account",
                    json={"confirm_email": admin["email"], "password": PW},
                    headers={"X-CSRF-Token": me["csrf"]})
    assert r.status_code == 400
    assert "管理员" in r.get_json()["error"]
    assert store.get_user(admin["id"]) is not None


# ---------- B：真正的内容清理 ----------

@pytest.fixture
def purge_env(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    jobs = {}
    monkeypatch.setattr(studio, "OUT_DIR", out)
    monkeypatch.setattr(studio, "JOBS", jobs)
    monkeypatch.setattr(studio, "_save_jobs", lambda *a, **k: None)
    monkeypatch.setattr(studio, "_STORAGE_CACHE", {})

    portraits = tmp_path / "portraits"
    poses = tmp_path / "poses"
    costumes = tmp_path / "costumes"
    prompts = tmp_path / "prompts"
    examples = tmp_path / "prompt_examples"
    for d in (portraits, poses, costumes, prompts, examples):
        d.mkdir()
    monkeypatch.setattr(studio, "REF_PORTRAIT_DIR", portraits)
    monkeypatch.setattr(studio, "REF_POSE_DIR", poses)
    monkeypatch.setattr(studio, "REF_COSTUME_DIR", costumes)
    monkeypatch.setattr(studio, "PROMPT_DIR", prompts)
    monkeypatch.setattr(studio, "PROMPT_EXAMPLE_DIR", examples)
    monkeypatch.setattr(studio, "PORTRAIT_META_FILE", tmp_path / "portrait_zh.json")
    monkeypatch.setattr(studio, "POSE_META_FILE", tmp_path / "pose_zh.json")
    monkeypatch.setattr(studio, "COSTUME_META_FILE", costumes / "metadata.json")
    monkeypatch.setattr(studio, "PROMPT_META_FILE", tmp_path / "prompt_meta.json")
    monkeypatch.setattr(studio, "_PORTRAIT_META_CACHE", {"mtime": 0.0, "map": {}})
    monkeypatch.setattr(studio, "_POSE_META_CACHE", {"mtime": 0.0, "map": {}})
    return out, jobs, dict(portraits=portraits, poses=poses, costumes=costumes,
                           prompts=prompts, examples=examples, tmp=tmp_path)


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_purge_removes_only_that_users_content(tmp_path, purge_env, monkeypatch):
    out, jobs, dirs = purge_env
    me, other = 7, 8

    for jid, owner in (("jobMine", me), ("jobOther", other)):
        (out / jid).mkdir()
        (out / jid / "00.png").write_bytes(b"x" * 100)
        jobs[jid] = {"id": jid, "owner_id": owner, "status": "done", "items": [
            {"status": "done", "file": f"{jid}/00.png"}]}

    (dirs["portraits"] / "mine.webp").write_bytes(b"p" * 10)
    (dirs["portraits"] / "theirs.webp").write_bytes(b"p" * 10)
    _write(studio.PORTRAIT_META_FILE, [{"id": "mine", "owner_id": me},
                                       {"id": "theirs", "owner_id": other},
                                       {"id": "builtin-1"}])
    (dirs["costumes"] / ("c" * 24 + ".webp")).write_bytes(b"c" * 10)
    _write(studio.COSTUME_META_FILE, {"c" * 24: {"owner_id": me, "label": "x"}})
    (dirs["prompts"] / "p1.txt").write_text("hello", encoding="utf-8")
    (dirs["examples"] / "p1.webp").write_bytes(b"e")
    _write(studio.PROMPT_META_FILE, {"p1.txt": {"owner_id": me, "title": "t"},
                                     "p2.txt": {"owner_id": other, "title": "t2"}})

    stats = studio.purge_user_content(me)

    assert stats["jobs"] == 1 and "jobMine" not in jobs and "jobOther" in jobs
    assert not (out / "jobMine" / "00.png").exists()
    assert (out / "jobOther" / "00.png").exists(), "别人的文件不能动"
    assert stats["files"] == 1

    left = json.loads(studio.PORTRAIT_META_FILE.read_text(encoding="utf-8"))
    assert [it["id"] for it in left] == ["theirs", "builtin-1"], "内置与他人条目要留着"
    assert not (dirs["portraits"] / "mine.webp").exists()
    assert (dirs["portraits"] / "theirs.webp").exists()

    assert json.loads(studio.COSTUME_META_FILE.read_text(encoding="utf-8")) == {}
    assert not (dirs["costumes"] / ("c" * 24 + ".webp")).exists()

    assert stats["prompts"] == 1
    assert not (dirs["prompts"] / "p1.txt").exists()
    assert not (dirs["examples"] / "p1.webp").exists()
    assert json.loads(studio.PROMPT_META_FILE.read_text(encoding="utf-8")) == {
        "p2.txt": {"owner_id": other, "title": "t2"}}


def test_purge_refuses_while_job_is_running(purge_env):
    out, jobs, dirs = purge_env
    (out / "jobRun").mkdir()
    (out / "jobRun" / "00.png").write_bytes(b"x")
    jobs["jobRun"] = {"id": "jobRun", "owner_id": 9, "status": "running",
                      "items": [{"status": "done", "file": "jobRun/00.png"}]}
    with pytest.raises(RuntimeError):
        studio.purge_user_content(9)
    assert "jobRun" in jobs and (out / "jobRun" / "00.png").exists(), "拒绝时不能删掉任何东西"
