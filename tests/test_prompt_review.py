"""提示词审核：用户投稿 → 管理员审核 → 其他人可见。

三条必须守住的边界：
1. 未过审的内容，除了本人和管理员，谁都看不到；
2. 老数据（无 status 字段的 20 条管理员公共提示词）不能被升级搞成“下架”；
3. 本人改了已过审的条目，要退回待审，否则等于绕过审核。
"""
import json

import pytest

import app as studio


ADMIN = {"id": 1, "role": "admin", "name": "admin"}
ALICE = {"id": 2, "role": "user", "name": "alice"}
BOB = {"id": 3, "role": "user", "name": "bob"}


@pytest.fixture
def env(monkeypatch, tmp_path):
    """隔离的 prompts 目录 + meta 文件 + 假登录用户。"""
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    examples = prompts / "examples"
    examples.mkdir()
    meta_file = tmp_path / "prompt_meta.json"
    monkeypatch.setattr(studio, "PROMPT_DIR", prompts)
    monkeypatch.setattr(studio, "PROMPT_EXAMPLE_DIR", examples)
    monkeypatch.setattr(studio, "PROMPT_META_FILE", meta_file)
    monkeypatch.setattr(studio, "_adult_access", lambda: True)
    return {"dir": prompts, "meta": meta_file, "tmp": tmp_path}


def login(monkeypatch, user):
    class G:
        pass
    g = G()
    g.user = user
    monkeypatch.setattr(studio, "g", g)
    return g


def write_prompt(env, name, text="a prompt", meta=None):
    (env["dir"] / name).write_text(text, encoding="utf-8")
    if meta is not None:
        data = {}
        if env["meta"].is_file():
            data = json.loads(env["meta"].read_text(encoding="utf-8"))
        data[name] = meta
        env["meta"].write_text(json.dumps(data), encoding="utf-8")


def read_meta(env):
    if not env["meta"].is_file():
        return {}
    return json.loads(env["meta"].read_text(encoding="utf-8"))


# ---------- 状态推断 ----------

def test_legacy_admin_prompt_is_approved_not_hidden():
    """升级时不能把现有 20 条公共提示词变成不可见。"""
    assert studio._prompt_status({"owner_id": None, "visibility": "public"}) == "approved"


def test_legacy_owned_prompt_defaults_to_draft():
    assert studio._prompt_status({"owner_id": 2, "visibility": "private"}) == "draft"


def test_explicit_status_wins():
    assert studio._prompt_status({"owner_id": 2, "status": "pending"}) == "pending"


# ---------- 可见性 ----------

def test_unapproved_is_only_visible_to_owner_and_admin(monkeypatch):
    login(monkeypatch, BOB)
    assert studio._prompt_entry_visible({"owner_id": 2, "status": "pending"}) is False
    assert studio._prompt_entry_visible({"owner_id": 2, "status": "draft"}) is False
    assert studio._prompt_entry_visible({"owner_id": 2, "status": "rejected"}) is False

    login(monkeypatch, ALICE)
    for status in ("draft", "pending", "rejected"):
        assert studio._prompt_entry_visible({"owner_id": 2, "status": status}) is True

    login(monkeypatch, ADMIN)
    assert studio._prompt_entry_visible({"owner_id": 2, "status": "pending"}) is True


def test_approved_is_visible_to_everyone(monkeypatch):
    login(monkeypatch, BOB)
    assert studio._prompt_entry_visible(
        {"owner_id": 2, "status": "approved", "visibility": "public"}) is True


# ---------- 提交 / 撤回 ----------

def test_owner_can_submit_draft_for_review(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "visibility": "private", "status": "draft"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompts/submit", method="POST",
                                         json={"name": "p1.txt"}):
        resp = studio.api_prompt_submit()
        body = resp.get_json() if hasattr(resp, "get_json") else resp[0].get_json()

    assert body["status"] == "pending"
    assert read_meta(env)["p1.txt"]["status"] == "pending"
    assert read_meta(env)["p1.txt"]["submitted_at"]


def test_other_user_cannot_submit_someone_elses_prompt(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "draft"})
    login(monkeypatch, BOB)

    with studio.app.test_request_context("/api/prompts/submit", method="POST",
                                         json={"name": "p1.txt"}):
        result = studio.api_prompt_submit()
    payload, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 403
    assert read_meta(env)["p1.txt"]["status"] == "draft"


def test_cannot_submit_already_approved(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "approved",
                                      "visibility": "public"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompts/submit", method="POST",
                                         json={"name": "p1.txt"}):
        result = studio.api_prompt_submit()
    payload, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 409


def test_owner_can_withdraw_pending(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompts/withdraw", method="POST",
                                         json={"name": "p1.txt"}):
        studio.api_prompt_withdraw()
    assert read_meta(env)["p1.txt"]["status"] == "draft"


# ---------- 管理员审核 ----------

def test_pending_list_is_admin_only(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompt-review/pending"):
        result = studio.api_prompt_review_pending()
    _payload, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 403


def test_admin_sees_pending_with_owner_label(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending",
                                      "title": "测试", "submitted_at": "2026-12-10T10:00:00"})
    login(monkeypatch, ADMIN)
    monkeypatch.setattr(studio.USER_STORE, "get_user",
                        lambda uid: {"name": "alice", "email": "a@b.c"})

    with studio.app.test_request_context("/api/prompt-review/pending"):
        resp = studio.api_prompt_review_pending()
        body = resp.get_json()

    assert body["count"] == 1
    row = body["pending"][0]
    assert row["name"] == "p1.txt"
    assert row["owner"] == "alice"


def test_approve_makes_it_public(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending",
                                      "visibility": "private"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompt-review/decide", method="POST",
                                         json={"name": "p1.txt", "action": "approve"}):
        studio.api_prompt_review_decide()

    m = read_meta(env)["p1.txt"]
    assert m["status"] == "approved"
    assert m["visibility"] == "public"
    assert m["reviewed_by"] == 1

    # 审核通过后 bob 能看到
    login(monkeypatch, BOB)
    assert studio._prompt_entry_visible(m) is True


def test_reject_keeps_private_and_stores_note(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending",
                                      "visibility": "private"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompt-review/decide", method="POST",
                                         json={"name": "p1.txt", "action": "reject",
                                               "note": "描述太笼统，请补充细节"}):
        studio.api_prompt_review_decide()

    m = read_meta(env)["p1.txt"]
    assert m["status"] == "rejected"
    assert m["visibility"] == "private"
    assert m["review_note"] == "描述太笼统，请补充细节"

    login(monkeypatch, BOB)
    assert studio._prompt_entry_visible(m) is False

    # 本人看得到，且拿到驳回理由
    login(monkeypatch, ALICE)
    fields = studio._prompt_review_fields(m)
    assert fields["can_edit"] is True
    assert fields["can_submit"] is True
    assert fields["review_note"].startswith("描述太笼统")


def test_non_admin_cannot_decide(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompt-review/decide", method="POST",
                                         json={"name": "p1.txt", "action": "approve"}):
        result = studio.api_prompt_review_decide()
    _payload, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 403
    assert read_meta(env)["p1.txt"]["status"] == "pending"


def test_bad_action_rejected(env, monkeypatch):
    write_prompt(env, "p1.txt", meta={"owner_id": 2, "status": "pending"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompt-review/decide", method="POST",
                                         json={"name": "p1.txt", "action": "delete_all"}):
        result = studio.api_prompt_review_decide()
    _payload, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 400


# ---------- 编辑退回待审 ----------

def test_owner_edit_of_approved_prompt_goes_back_to_pending(env, monkeypatch):
    """否则用户可以借“再编辑”把任何内容塞进已公开的条目。"""
    write_prompt(env, "p1.txt", text="orig",
                 meta={"owner_id": 2, "status": "approved", "visibility": "public"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompts", method="POST", json={
            "name": "p1.txt", "title": "新标题", "category": "换衣",
            "description": "", "text": "偷偷改的内容", "negative": ""}):
        studio.api_prompt_save()

    m = read_meta(env)["p1.txt"]
    assert m["status"] == "pending"
    assert m["submitted_at"]


def test_admin_edit_of_approved_prompt_stays_approved(env, monkeypatch):
    """管理员直接改公共条目不该给自己加一道审核。"""
    write_prompt(env, "legacy.txt", text="orig",
                 meta={"owner_id": None, "visibility": "public"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompts", method="POST", json={
            "name": "legacy.txt", "title": "改过", "category": "换衣",
            "description": "", "text": "new text", "negative": ""}):
        studio.api_prompt_save()

    m = read_meta(env)["legacy.txt"]
    assert studio._prompt_status(m) == "approved"
