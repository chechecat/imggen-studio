import uuid

import app as app_module


def test_login_and_admin_page_api():
    store = app_module.USER_STORE
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    store.create_user(email, "Field-Note-7q4v", "Admin", role="admin", status="active")
    client = app_module.app.test_client()
    assert client.get("/api/jobs").status_code == 401
    r = client.post("/api/auth/login", json={"email": email, "password": "Field-Note-7q4v"})
    assert r.status_code == 200
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/admin/users").status_code == 200


def test_root_serves_login_when_logged_out_and_studio_when_logged_in():
    store = app_module.USER_STORE
    email = f"ui-{uuid.uuid4().hex[:8]}@example.com"
    store.create_user(email, "Field-Note-7q4v", "UiUser", role="user", status="active")
    client = app_module.app.test_client()

    logged_out = client.get("/")
    assert logged_out.status_code == 200
    assert b'id="tab-register"' in logged_out.data
    assert b'id="view-workbench"' not in logged_out.data

    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert b'id="tab-register"' in login_page.data

    assert client.post("/api/auth/login", json={"email": email, "password": "Field-Note-7q4v"}).status_code == 200

    logged_in = client.get("/")
    assert logged_in.status_code == 200
    assert b'id="view-workbench"' in logged_in.data


def test_storage_endpoint_and_quota_block(monkeypatch):
    store = app_module.USER_STORE
    email = f"quota-{uuid.uuid4().hex[:8]}@example.com"
    user = store.create_user(email, "Field-Note-7q4v", "QuotaUser", status="active",
                             storage_quota_mb=1)
    client = app_module.app.test_client()
    assert client.post("/api/auth/login", json={"email": email,
                                                "password": "Field-Note-7q4v"}).status_code == 200

    me = client.get("/api/storage/me").get_json()
    assert me["quota_mb"] == 1
    assert me["quota_bytes"] == 1024 * 1024
    assert me["used_bytes"] >= 0

    # 模拟已用 5 MB，超过 1 MB 配额 -> 提交任务被 413 拦截
    monkeypatch.setattr(app_module, "_user_storage_bytes", lambda uid: 5 * 1024 * 1024)
    app_module._invalidate_storage_cache()
    r = client.post("/api/studio/jobs", data={"mode": "compose"})
    assert r.status_code == 413
    assert "存储空间" in r.get_json()["error"]

    # 管理员不受配额限制
    admin_email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    store.create_user(admin_email, "Field-Note-7q4v", "AdminQ", role="admin", status="active")
    admin_client = app_module.app.test_client()
    admin_client.post("/api/auth/login", json={"email": admin_email,
                                               "password": "Field-Note-7q4v"})
    assert admin_client.get("/api/storage/me").get_json()["quota_mb"] == 0
