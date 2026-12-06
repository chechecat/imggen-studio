import app as app_module


def test_api_requires_login():
    client = app_module.app.test_client()
    response = client.get("/api/jobs")
    assert response.status_code == 401
    assert response.get_json()["error"] == "未登录"
