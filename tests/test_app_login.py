import uuid

import app as app_module


def test_login_and_admin_page_api():
    store = app_module.USER_STORE
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    store.create_user(email, "password123", "Admin", role="admin", status="active")
    client = app_module.app.test_client()
    assert client.get("/api/jobs").status_code == 401
    r = client.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert r.status_code == 200
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/admin/users").status_code == 200


def test_root_serves_login_when_logged_out_and_studio_when_logged_in():
    store = app_module.USER_STORE
    email = f"ui-{uuid.uuid4().hex[:8]}@example.com"
    store.create_user(email, "password123", "UiUser", role="user", status="active")
    client = app_module.app.test_client()

    logged_out = client.get("/")
    assert logged_out.status_code == 200
    assert b'id="tab-register"' in logged_out.data
    assert b'id="view-workbench"' not in logged_out.data

    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert b'id="tab-register"' in login_page.data

    assert client.post("/api/auth/login", json={"email": email, "password": "password123"}).status_code == 200

    logged_in = client.get("/")
    assert logged_in.status_code == 200
    assert b'id="view-workbench"' in logged_in.data
