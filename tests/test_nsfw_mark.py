"""成人内容标记：能手动标记，且只有管理员能改。

背景（实测）：20 条公共提示词里有 18 条被关键词判断误判为成人，
普通用户只能看到 2 条。所以要让管理员逐条确认，而不是靠猜。
同时不能放开给作者自己设 —— 否则把露骨内容标成"非成人"就能绕过 18+ 门禁。
"""
import json

import pytest

import app as studio


ADMIN = {"id": 1, "role": "admin", "name": "admin"}
ALICE = {"id": 2, "role": "user", "name": "alice"}
BOB = {"id": 3, "role": "user", "name": "bob"}


@pytest.fixture
def env(monkeypatch, tmp_path):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    examples = prompts / "examples"
    examples.mkdir()
    meta_file = tmp_path / "prompt_meta.json"
    monkeypatch.setattr(studio, "PROMPT_DIR", prompts)
    monkeypatch.setattr(studio, "PROMPT_EXAMPLE_DIR", examples)
    monkeypatch.setattr(studio, "PROMPT_META_FILE", meta_file)
    monkeypatch.setattr(studio, "_adult_access", lambda: False)   # 默认未开 18+
    return {"dir": prompts, "meta": meta_file}


def login(monkeypatch, user):
    class G:
        pass
    g = G()
    g.user = user
    monkeypatch.setattr(studio, "g", g)


def write(env, name, meta):
    (env["dir"] / name).write_text("prompt body", encoding="utf-8")
    data = {}
    if env["meta"].is_file():
        data = json.loads(env["meta"].read_text(encoding="utf-8"))
    data[name] = meta
    env["meta"].write_text(json.dumps(data), encoding="utf-8")


def read(env):
    return json.loads(env["meta"].read_text(encoding="utf-8"))


# ---------- 判断优先级 ----------

def test_manual_mark_overrides_keyword_guess():
    # 标题含"高清化"（安全关键词），但管理员标了成人 → 以标记为准
    assert studio._prompt_is_adult({"nsfw": True, "title": "高清化"}, "高清化", "") is True
    # 标题不含安全词，但管理员标了非成人 → 以标记为准
    assert studio._prompt_is_adult({"nsfw": False, "title": "换衣"}, "换衣", "") is False


def test_unmarked_falls_back_to_keyword():
    assert studio._prompt_is_adult({}, "高清修复", "") is False
    assert studio._prompt_is_adult({}, "换衣", "") is True


def test_nsfw_source_reports_manual_or_guess():
    assert studio._prompt_nsfw_source({"nsfw": True}) == "manual"
    assert studio._prompt_nsfw_source({"nsfw": False}) == "manual"
    assert studio._prompt_nsfw_source({}) == "guess"


# ---------- 权限 ----------

def test_only_admin_review_fields_expose_can_set_nsfw(monkeypatch):
    login(monkeypatch, ADMIN)
    assert studio._prompt_review_fields({})["can_set_nsfw"] is True
    login(monkeypatch, ALICE)
    assert studio._prompt_review_fields({"owner_id": 2})["can_set_nsfw"] is False


def test_admin_can_mark_prompt(env, monkeypatch):
    write(env, "p1.txt", {"owner_id": None, "visibility": "public", "title": "换衣"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompts", method="POST", json={
            "name": "p1.txt", "title": "换衣", "category": "换衣",
            "description": "", "text": "body", "negative": "", "nsfw": False}):
        studio.api_prompt_save()

    m = read(env)["p1.txt"]
    assert m["nsfw"] is False
    assert m["nsfw_marked_by"] == 1


def test_admin_can_clear_mark_back_to_unmarked(env, monkeypatch):
    write(env, "p1.txt", {"owner_id": None, "nsfw": True, "title": "换衣"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompts", method="POST", json={
            "name": "p1.txt", "title": "换衣", "category": "换衣",
            "description": "", "text": "body", "negative": "", "nsfw": None}):
        studio.api_prompt_save()

    assert "nsfw" not in read(env)["p1.txt"]


def test_author_cannot_set_nsfw_to_bypass_gate(env, monkeypatch):
    """作者把内容标成非成人 → 必须无效，否则能绕过 18+ 门禁。"""
    write(env, "p1.txt", {"owner_id": 2, "status": "draft", "title": "换衣"})
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/prompts", method="POST", json={
            "name": "p1.txt", "title": "换衣", "category": "换衣",
            "description": "", "text": "body", "negative": "", "nsfw": False}):
        studio.api_prompt_save()

    assert "nsfw" not in read(env)["p1.txt"]


# ---------- 管理员必须能看见全部（否则无法标记） ----------

def test_admin_sees_adult_prompts_in_list(env, monkeypatch):
    write(env, "adult.txt", {"owner_id": None, "visibility": "public",
                            "title": "换衣", "category": "换衣"})
    login(monkeypatch, ADMIN)

    with studio.app.test_request_context("/api/prompts"):
        body = studio.api_prompts().get_json()
    assert "adult.txt" in [r["name"] for r in body["prompts"]]


def test_normal_user_still_gated(env, monkeypatch):
    write(env, "adult.txt", {"owner_id": None, "visibility": "public",
                            "title": "换衣", "category": "换衣"})
    login(monkeypatch, BOB)

    with studio.app.test_request_context("/api/prompts"):
        body = studio.api_prompts().get_json()
    assert "adult.txt" not in [r["name"] for r in body["prompts"]]


def test_marked_safe_is_visible_to_normal_user(env, monkeypatch):
    """管理员标为非成人后，普通用户就能看到 —— 这是本次改动的核心收益。"""
    write(env, "safe.txt", {"owner_id": None, "visibility": "public",
                            "title": "换衣", "category": "换衣", "nsfw": False})
    login(monkeypatch, BOB)

    with studio.app.test_request_context("/api/prompts"):
        body = studio.api_prompts().get_json()
    assert "safe.txt" in [r["name"] for r in body["prompts"]]
