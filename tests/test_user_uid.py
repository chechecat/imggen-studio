"""用户对外 ID：6 位随机英文数字。

顺序主键会暴露「一共注册过多少人」「谁是第一个」这类信息，所以对外只给随机码；
数值主键仍留在库里当外键（jobs/素材/积分流水都指着它）。
"""
import re
import sqlite3

import pytest
from flask import Flask

import user_system as us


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


def _uid_ok(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9]{6}", value))


def test_new_user_gets_random_six_char_uid(store):
    user = store.create_user("a@example.invalid", "Field-Note-7q4v", "A", status="active")
    assert _uid_ok(user["uid"])
    assert isinstance(user["id"], int)          # 内部主键仍是整数
    assert user["uid"] != str(user["id"])


def test_uids_are_unique_across_many_users(store):
    uids = {store.create_user(f"u{i}@example.invalid", "Field-Note-7q4v", f"U{i}",
                              status="active")["uid"] for i in range(50)}
    assert len(uids) == 50
    assert all(_uid_ok(u) for u in uids)


def test_uid_alphabet_avoids_lookalikes(store):
    """0/O/o、1/l/I 不该出现：这串 ID 是要念给人、抄下来的。"""
    uids = "".join(store.create_user(f"x{i}@example.invalid", "Field-Note-7q4v", "X",
                                     status="active")["uid"] for i in range(60))
    assert not (set(uids) & set("0Oo1lI"))


def test_public_user_exposes_uid_not_sequence(store):
    user = store.create_user("p@example.invalid", "Field-Note-7q4v", "P", status="active")
    public = us._public_user(user)
    assert public["id"] == user["uid"]
    assert public["uid"] == user["uid"]
    assert public["id"] != user["id"]


def test_resolve_id_accepts_uid_and_legacy_number(store):
    user = store.create_user("r@example.invalid", "Field-Note-7q4v", "R", status="active")
    assert store.resolve_id(user["uid"]) == user["id"]
    assert store.resolve_id(str(user["id"])) == user["id"]   # 旧链接/书签
    with pytest.raises(LookupError):
        store.resolve_id("zzzzzz")
    with pytest.raises(LookupError):
        store.resolve_id("")


def test_init_db_backfills_uid_for_old_rows(tmp_path):
    """升级前建的库没有 uid 列：加列 + 补随机码，且必须幂等。"""
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE,"
        " password_hash TEXT NOT NULL, display_name TEXT NOT NULL,"
        " role TEXT NOT NULL DEFAULT 'user', status TEXT NOT NULL DEFAULT 'pending',"
        " credits INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, approved_at TEXT,"
        " approved_by INTEGER);"
    )
    for email in ("old1@example.invalid", "old2@example.invalid"):
        con.execute("INSERT INTO users (email, password_hash, display_name, created_at)"
                    " VALUES (?, 'x', ?, '2026-01-01T00:00:00')", (email, email))
    con.commit()
    con.close()

    store = us.UserStore(db)
    store.init_db()
    first = {u["email"]: u["uid"] for u in store.list_users()}
    assert all(_uid_ok(v) for v in first.values())
    assert len(set(first.values())) == 2

    store.init_db()          # 重启不重发
    assert {u["email"]: u["uid"] for u in store.list_users()} == first


def test_admin_routes_accept_uid(client, store):
    """管理员按 6 位码操作；旧数字 ID 依旧能用，不能把现有书签打死。"""
    store.create_user("admin3@example.invalid", "Field-Note-7q4v", "A3",
                      role="admin", status="active")
    u = store.create_user("target@example.invalid", "Field-Note-7q4v", "T", status="pending")
    client.post("/api/auth/login", json={"email": "admin3@example.invalid",
                                        "password": "Field-Note-7q4v"})
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    headers = {"X-CSRF-Token": csrf}

    assert client.post(f"/api/admin/users/{u['uid']}/approve", headers=headers).status_code == 200
    assert client.post(f"/api/admin/users/{u['id']}/block", headers=headers).status_code == 200     # 旧数字
    assert store.get_user(u["id"])["status"] == "blocked"
    assert client.post("/api/admin/users/zzzzzz/approve", headers=headers).status_code == 404


def test_login_response_hides_sequence(client, store):
    store.create_user("vis@example.invalid", "Field-Note-7q4v", "V", status="active")
    data = client.post("/api/auth/login", json={
        "email": "vis@example.invalid", "password": "Field-Note-7q4v"}).get_json()
    assert _uid_ok(data["user"]["id"])
    assert data["user"]["id"] == data["user"]["uid"]
