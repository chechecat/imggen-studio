"""重复邮箱注册必须给出可读原因。

真实反馈：用已注册的邮箱再注册一次，界面只显示「注册失败」，
没有任何原因 —— 因为后端返回的 error 字段就是这几个字，
正好等于前端的兜底文案，看起来像没报错。

这里钉住：
1. 三种账号状态各给不同提示，且都提到「邮箱」和下一步；
2. 失败时不能把邀请码烧掉（先 consume 再 create，create 失败要退）；
3. 并发撞唯一索引也不能 500。
"""
import uuid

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
def client(store, monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(us.create_auth_blueprint(store))
    monkeypatch.setattr(us, "_ATTEMPTS", {})
    return app.test_client()


def do_register(client, email, password=GOOD, invite=""):
    return client.post("/api/auth/register", json={
        "email": email, "password": password, "display_name": "D",
        "invite_code": invite,
    })


# ---------- 三种状态各给不同原因 ----------

def test_duplicate_active_email_says_already_registered(client, store):
    email = f"dup-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "A", status="active")
    r = do_register(client, email)
    assert r.status_code == 409
    msg = r.get_json()["error"]
    assert msg != "注册失败", "不能只回一句注册失败"
    assert "已经注册过" in msg
    assert "登录" in msg, "要告诉用户下一步是登录"


def test_duplicate_pending_email_mentions_review_and_invite(client, store):
    email = f"pend-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "P", status="pending")
    r = do_register(client, email)
    assert r.status_code == 409
    msg = r.get_json()["error"]
    assert "审核" in msg
    assert "邀请码" in msg, "pending 用户应该知道可以用邀请码激活"


def test_duplicate_blocked_email_says_contact_admin(client, store):
    email = f"blk-{uuid.uuid4().hex[:8]}@example.invalid"
    u = store.create_user(email, GOOD, "B", status="active")
    store.set_status(u["id"], "blocked")
    r = do_register(client, email)
    assert r.status_code == 409
    msg = r.get_json()["error"]
    assert "停用" in msg
    assert "管理员" in msg


def test_three_states_give_different_messages(client, store):
    msgs = []
    for status in ("active", "pending", "blocked"):
        email = f"diff-{status}-{uuid.uuid4().hex[:6]}@example.invalid"
        u = store.create_user(email, GOOD, "X", status="active")
        if status != "active":
            store.set_status(u["id"], status)
        msgs.append(do_register(client, email).get_json()["error"])
    assert len(set(msgs)) == 3, "三种状态应该给出三条不同提示：%s" % msgs


# ---------- 失败不能烧掉邀请码 ----------

def test_duplicate_email_does_not_consume_invite(client, store):
    """预查就拦住了，码根本没被碰。"""
    email = f"keep-{uuid.uuid4().hex[:8]}@example.invalid"
    store.create_user(email, GOOD, "K", status="active")
    code = store.create_invite(1, credits_bonus=100)
    r = do_register(client, email, invite=code)
    assert r.status_code == 409
    assert store.get_invite(code)["uses_left"] == 1, "失败的注册不能消耗邀请码"


def test_integrity_error_path_releases_invite(client, store, monkeypatch):
    """并发撞唯一索引：预查通过但插入失败，码必须退回。"""
    email = f"race-{uuid.uuid4().hex[:8]}@example.invalid"
    code = store.create_invite(1, credits_bonus=100)

    original_get = store.get_user_by_email
    calls = {"n": 0}

    def fake_get(addr):
        # 第一次（预查）假装不存在，制造“预查通过”的局面
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return original_get(addr)

    monkeypatch.setattr(store, "get_user_by_email", fake_get)

    # 让 create_user 抛 IntegrityError
    def boom(*a, **kw):
        raise us.sqlite3.IntegrityError("UNIQUE constraint failed: users.email")

    monkeypatch.setattr(store, "create_user", boom)

    r = do_register(client, email, invite=code)
    assert r.status_code == 409, "并发冲突应该是 409 而不是 500"
    assert store.get_invite(code)["uses_left"] == 1, "插入失败必须把邀请码退回"


# ---------- 正常情况不受影响 ----------

def test_new_email_still_registers(client):
    email = f"fresh-{uuid.uuid4().hex[:8]}@example.invalid"
    r = do_register(client, email)
    assert r.status_code == 201
    assert r.get_json()["user"]["status"] == "pending"


def test_new_email_with_invite_is_active_and_bonused(client, store):
    email = f"freshinv-{uuid.uuid4().hex[:8]}@example.invalid"
    code = store.create_invite(1, credits_bonus=321)
    r = do_register(client, email, invite=code)
    assert r.status_code == 201
    body = r.get_json()["user"]
    assert body["status"] == "active"
    assert body["credits"] == 321
    assert store.get_invite(code)["uses_left"] == 0
