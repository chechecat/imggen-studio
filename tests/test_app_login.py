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
