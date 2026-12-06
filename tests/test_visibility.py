from user_system import can_access_job, material_visible


def test_job_visibility():
    assert can_access_job({"id": 1, "role": "user"}, {"owner_id": 1})
    assert not can_access_job({"id": 2, "role": "user"}, {"owner_id": 1})
    assert can_access_job({"id": 2, "role": "admin"}, {"owner_id": 1})


def test_material_visibility():
    user = {"id": 2, "role": "user"}
    assert material_visible(user, {"visibility": "public", "owner_id": None})
    assert material_visible(user, {"visibility": "private", "owner_id": 2})
    assert not material_visible(user, {"visibility": "private", "owner_id": 1})
