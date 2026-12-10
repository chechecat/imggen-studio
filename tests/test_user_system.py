import pytest
from flask import Flask

from user_system import (SESSION_COOKIE, UserStore, create_admin_blueprint,
                         create_auth_blueprint, job_credit_cost,
                         material_visible, can_access_job)


@pytest.fixture
def store(tmp_path):
    s = UserStore(tmp_path / "app.db")
    s.init_db()
    return s


@pytest.fixture
def client(store):
    app = Flask(__name__)
    app.secret_key = "test"
    app.extensions["user_store"] = store
    app.register_blueprint(create_auth_blueprint(store))
    app.register_blueprint(create_admin_blueprint(store))
    return app.test_client()


def register(client, email="a@example.com", password="Field-Note-7q4v", **extra):
    return client.post("/api/auth/register", json={
        "email": email, "password": password, "display_name": "Alice", **extra,
    })


def test_register_pending_and_login(client, store):
    r = register(client)
    assert r.status_code == 201
    assert r.get_json()["user"]["status"] == "pending"
    r = client.post("/api/auth/login", json={"email": "a@example.com", "password": "Field-Note-7q4v"})
    assert r.status_code == 200
    assert r.get_json()["csrf"]
    me = client.get("/api/auth/me").get_json()
    assert me["user"]["email"] == "a@example.com"
    assert me["csrf"]


def test_invite_registers_active(client, store):
    code = store.create_invite(created_by=1, uses_left=1)
    r = register(client, "b@example.com", invite_code=code)
    assert r.get_json()["user"]["status"] == "active"


def test_credits_reserve_and_refund(store):
    user = store.create_user("c@example.com", "Field-Note-7q4v", "C", status="active", credits=10)
    assert store.reserve_credits(user["id"], 4, "job-1") is True
    assert store.get_user(user["id"])["credits"] == 6
    store.refund_credits(user["id"], 4, "job-1")
    assert store.get_user(user["id"])["credits"] == 10


def test_admin_approve_and_credit(client, store):
    admin = store.create_user("admin@example.com", "Field-Note-7q4v", "Admin",
                              role="admin", status="active")
    login = client.post("/api/auth/login", json={
        "email": "admin@example.com", "password": "Field-Note-7q4v",
    }).get_json()
    csrf = login["csrf"]
    u = store.create_user("u@example.com", "Field-Note-7q4v", "User")
    r = client.post(f"/api/admin/users/{u['id']}/approve", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    r = client.post(f"/api/admin/users/{u['id']}/credits", json={"delta": 20},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert store.get_user(u["id"])["credits"] == 20


def test_admin_requires_csrf_and_role(client, store):
    store.create_user("admin@example.com", "Field-Note-7q4v", "Admin", role="admin", status="active")
    store.create_user("u@example.com", "Field-Note-7q4v", "User", status="active")
    client.post("/api/auth/login", json={"email": "u@example.com", "password": "Field-Note-7q4v"})
    assert client.get("/api/admin/users").status_code == 403


def test_job_and_material_visibility():
    assert can_access_job({"id": 1, "role": "user"}, {"owner_id": 1})
    assert not can_access_job({"id": 2, "role": "user"}, {"owner_id": 1})
    assert can_access_job({"id": 2, "role": "admin"}, {"owner_id": 1})
    user = {"id": 2, "role": "user"}
    assert material_visible(user, {"visibility": "public", "owner_id": None})
    assert material_visible(user, {"visibility": "private", "owner_id": 2})
    assert not material_visible(user, {"visibility": "private", "owner_id": 1})


def test_job_cost():
    assert job_credit_cost("edit", 1, 0) == 1
    assert job_credit_cost("compose_none", 4, 0) == 4
    assert job_credit_cost("i2v", 1, 3) == 15


def test_storage_quota_defaults_and_update(client, store):
    user = store.create_user("q@example.com", "Field-Note-7q4v", "Q", status="active")
    assert store.get_user(user["id"])["storage_quota_mb"] == 2048
    admin = store.create_user("aq@example.com", "Field-Note-7q4v", "AQ",
                              role="admin", status="active")
    assert store.get_user(admin["id"])["storage_quota_mb"] == 0

    login = client.post("/api/auth/login", json={
        "email": "aq@example.com", "password": "Field-Note-7q4v",
    }).get_json()
    csrf = login["csrf"]
    r = client.post(f"/api/admin/users/{user['id']}/storage-quota",
                    json={"quota_mb": 512}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.get_json()["storage_quota_mb"] == 512
    assert store.get_user(user["id"])["storage_quota_mb"] == 512

    bad = client.post(f"/api/admin/users/{user['id']}/storage-quota",
                      json={"quota_mb": -1}, headers={"X-CSRF-Token": csrf})
    assert bad.status_code == 400

    # 普通用户不能改配额
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"email": "q@example.com", "password": "Field-Note-7q4v"})
    assert client.post(f"/api/admin/users/{user['id']}/storage-quota",
                       json={"quota_mb": 0}).status_code == 403


def test_storage_quota_listed_in_admin_users(client, store):
    store.create_user("admin2@example.com", "Field-Note-7q4v", "A2",
                      role="admin", status="active")
    u = store.create_user("u2@example.com", "Field-Note-7q4v", "U2", status="active")
    client.post("/api/auth/login", json={
        "email": "admin2@example.com", "password": "Field-Note-7q4v",
    })
    data = client.get("/api/admin/users").get_json()
    row = next(item for item in data["users"] if item["id"] == u["uid"])
    assert row["storage_quota_mb"] == 2048
    assert row["storage_used_bytes"] == 0


def test_change_password_validation_and_sessions(client, store):
    user = store.create_user("pw@example.com", "Old-Field-7q4v", "PwUser", status="active")
    other_token, _ = store.create_session(user["id"])

    # Unauthenticated request rejected
    assert client.post("/api/auth/change-password", json={
        "old_password": "Old-Field-7q4v", "new_password": "New-Field-7q4v",
    }).status_code == 401

    login = client.post("/api/auth/login", json={
        "email": "pw@example.com", "password": "Old-Field-7q4v",
    }).get_json()
    csrf = login["csrf"]

    # Missing CSRF rejected
    assert client.post("/api/auth/change-password", json={
        "old_password": "Old-Field-7q4v", "new_password": "New-Field-7q4v",
    }).status_code == 403

    # Wrong current password rejected
    r = client.post("/api/auth/change-password", json={
        "old_password": "wrongpass", "new_password": "New-Field-7q4v",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400

    # Short new password rejected
    r = client.post("/api/auth/change-password", json={
        "old_password": "Old-Field-7q4v", "new_password": "short",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400

    # Valid password change succeeds, keeps current session, revokes other sessions
    r = client.post("/api/auth/change-password", json={
        "old_password": "Old-Field-7q4v", "new_password": "New-Field-7q4v",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    assert store.user_from_session(other_token) is None

    # Old password fails, new password succeeds
    assert client.post("/api/auth/login", json={
        "email": "pw@example.com", "password": "Old-Field-7q4v",
    }).status_code == 401
    assert client.post("/api/auth/login", json={
        "email": "pw@example.com", "password": "New-Field-7q4v",
    }).status_code == 200
