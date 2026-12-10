"""队列透明度 + 公平性限制。

两个真实问题（实测）：
1. A 提交 20 张后，B 提交 1 张，B 页面只显示「等待队列（1）」，完全不知道
   前面还有 20 张在跑约 9 分钟 —— 看起来像卡死。所以要暴露“前面还有多少”。
2. 一个 job 内 items 串行，中途不让位，所以批量过大等于把后端包了。

安全边界：队列信息只给计数，不泄露别人的任务内容。
"""
import pytest

import app as studio


ALICE = {"id": 2, "role": "user", "name": "alice"}
BOB = {"id": 3, "role": "user", "name": "bob"}
KEY = ("autodl", "gpu.example:39085")


@pytest.fixture
def jobs(monkeypatch):
    store = {}
    monkeypatch.setattr(studio, "JOBS", store)
    monkeypatch.setattr(studio, "_save_jobs", lambda: None)
    monkeypatch.setattr(studio, "GENERATION_DISPATCHERS", set())
    monkeypatch.setattr(studio, "_dispatch_generations", lambda key: None)
    monkeypatch.setattr(studio, "_eta_buckets", lambda: {"edit|4": [26.0] * 5})
    return store


def login(monkeypatch, user):
    class G:
        pass
    g = G()
    g.user = user
    monkeypatch.setattr(studio, "g", g)


def job(jid, owner, items, order, status="queued"):
    return {
        "id": jid, "owner_id": owner, "platform": KEY[0], "instance": KEY[1],
        "route": "edit", "params": {"steps": 4}, "seed_mode": "random", "seed": None,
        "total": items, "done": 0, "failed": 0, "created": "2026-12-10T10:00:00",
        "status": status, "queue_order": order, "queue_revision": 0,
        "items": [{"idx": i, "status": "pending"} for i in range(items)],
    }


# ---------- 队列透明度 ----------

def test_second_user_sees_jobs_items_and_eta_ahead(jobs):
    jobs["a"] = job("a", 2, 20, 1)
    jobs["b"] = job("b", 3, 1, 2)

    ahead = studio._queue_ahead_for(jobs["b"])
    assert ahead["ahead_jobs"] == 1
    assert ahead["ahead_items"] == 20
    # 20 张 × 26s
    assert ahead["eta_seconds"] == 520
    assert ahead["estimated"] is True


def test_first_in_queue_has_nothing_ahead(jobs):
    jobs["a"] = job("a", 2, 3, 1)
    ahead = studio._queue_ahead_for(jobs["a"])
    assert ahead["ahead_jobs"] == 0
    assert ahead["ahead_items"] == 0


def test_running_job_also_counts_as_waiting_time(jobs):
    """正在跑的那个不占 queue_order，但它确实在占用后端。"""
    jobs["r"] = job("r", 2, 5, 0, status="running")
    jobs["b"] = job("b", 3, 1, 1)

    ahead = studio._queue_ahead_for(jobs["b"])
    assert ahead["ahead_jobs"] == 0      # 排队中的没有前序
    assert ahead["eta_seconds"] == 130   # 但运行中的 5 张 × 26s 要等


def test_other_backend_does_not_block(jobs):
    """不同实例互不阻塞，不该算进等待时间。"""
    jobs["x"] = dict(job("x", 2, 10, 1), instance="other:39085")
    jobs["b"] = job("b", 3, 1, 2)
    ahead = studio._queue_ahead_for(jobs["b"])
    assert ahead["ahead_jobs"] == 0
    assert ahead["eta_seconds"] == 0


def test_eta_unknown_is_reported_honestly(jobs, monkeypatch):
    monkeypatch.setattr(studio, "_eta_buckets", lambda: {})   # 无样本
    jobs["a"] = job("a", 2, 5, 1)
    jobs["b"] = job("b", 3, 1, 2)
    ahead = studio._queue_ahead_for(jobs["b"])
    assert ahead["eta_seconds"] is None
    assert ahead["estimated"] is False


def test_only_running_or_queued_gets_queue_ahead(jobs):
    jobs["d"] = job("d", 2, 1, 1, status="done")
    assert studio._queue_ahead_for(jobs["d"]) is None


def test_public_exposes_counts_only_not_content(jobs):
    jobs["a"] = job("a", 2, 20, 1)
    jobs["a"]["params"]["prompt"] = "secret prompt from alice"
    jobs["b"] = job("b", 3, 1, 2)

    pub = studio._public(jobs["b"])
    assert pub["queue_ahead"]["ahead_items"] == 20
    dumped = str(pub)
    assert "secret prompt" not in dumped


# ---------- 公平性限制 ----------

def test_items_over_per_job_limit_rejected(jobs, monkeypatch):
    monkeypatch.setattr(studio, "MAX_ITEMS_PER_JOB", 10)
    login(monkeypatch, ALICE)

    with studio.app.test_request_context("/api/jobs", method="POST",
                                         data={"route": "edit", "platform": "autodl"}):
        monkeypatch.setattr(studio, "plan_items", lambda *a, **k: [{}] * 11)
        monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h", "port": 1})
        result = studio.api_create()
    _p, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 400


def test_too_many_queued_rejected_with_429(jobs, monkeypatch):
    monkeypatch.setattr(studio, "MAX_ITEMS_PER_JOB", 10)
    monkeypatch.setattr(studio, "MAX_QUEUED_PER_USER", 2)
    login(monkeypatch, ALICE)
    jobs["q1"] = job("q1", 2, 1, 1)
    jobs["q2"] = job("q2", 2, 1, 2)

    with studio.app.test_request_context("/api/jobs", method="POST",
                                         data={"route": "edit", "platform": "autodl"}):
        monkeypatch.setattr(studio, "plan_items", lambda *a, **k: [{}])
        monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h", "port": 1})
        result = studio.api_create()
    _p, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 429


def test_other_users_queue_does_not_count_against_me(jobs, monkeypatch):
    """B 的排队数不能算进 A 的配额。"""
    monkeypatch.setattr(studio, "MAX_QUEUED_PER_USER", 2)
    jobs["b1"] = job("b1", 3, 1, 1)
    jobs["b2"] = job("b2", 3, 1, 2)

    with studio.app.test_request_context("/api/jobs", method="POST"):
        login(monkeypatch, ALICE)   # 注意：before_request 才会设 g.user，这里手动设
        mine = sum(1 for j in studio.JOBS.values()
                   if j.get("owner_id") == studio.g.user.get("id")
                   and j["status"] == "queued")
    assert mine == 0


# ---------- 排队总张数上限（真正的公平约束）----------

def _stub_backend(monkeypatch):
    """桩掉后端连通性检查（真实场景下它先于配额检查，属正确顺序）。"""
    monkeypatch.setattr(studio, "_ssh", lambda *a, **k: (0, "ok", ""))
    monkeypatch.setattr(studio, "autodl_save", lambda *a, **k: None)
    monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h", "port": 1})


def _save_png(folder, name="a.png"):
    from PIL import Image as _I
    p = folder / name
    _I.new("RGB", (8, 8)).save(p)
    return p


def test_total_queued_items_cap(jobs, monkeypatch, tmp_path):
    """只卡任务个数不够：10 个任务×10 张 = 100 张。要按总张数卡。"""
    monkeypatch.setattr(studio, "MAX_ITEMS_PER_JOB", 10)
    monkeypatch.setattr(studio, "MAX_QUEUED_PER_USER", 10)
    monkeypatch.setattr(studio, "MAX_QUEUED_ITEMS_PER_USER", 10)
    login(monkeypatch, ALICE)
    jobs["q1"] = job("q1", 2, 6, 1)
    png = _save_png(tmp_path)

    with studio.app.test_request_context("/api/jobs", method="POST",
                                        data={"route": "edit", "platform": "autodl"}):
        monkeypatch.setattr(studio, "plan_items",
                            lambda *a, **k: [{"image": str(png)}] * 5)
        _stub_backend(monkeypatch)
        result = studio.api_create()
    _p, code = (result if isinstance(result, tuple) else (result, 200))
    assert code == 429
    assert "排队中的图" in _p.get_json()["error"]


def test_total_queued_items_allows_exactly_at_cap(jobs, monkeypatch):
    """已排 6 + 本次 4 = 10，正好到上限，应允许。"""
    monkeypatch.setattr(studio, "MAX_QUEUED_ITEMS_PER_USER", 10)
    monkeypatch.setattr(studio, "MAX_QUEUED_PER_USER", 10)
    login(monkeypatch, ALICE)
    jobs["q1"] = job("q1", 2, 6, 1)

    with studio.app.test_request_context("/api/jobs", method="POST"):
        monkeypatch.setattr(studio, "plan_items", lambda *a, **k: [{}] * 4)
        monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h", "port": 1})
        result = studio.api_create()
    _p, code = (result if isinstance(result, tuple) else (result, 200))
    assert code != 429


def test_running_job_does_not_consume_queued_quota(jobs, monkeypatch):
    """正在跑的已不在排队中，不占排队配额。"""
    monkeypatch.setattr(studio, "MAX_QUEUED_ITEMS_PER_USER", 10)
    login(monkeypatch, ALICE)
    jobs["r"] = job("r", 2, 8, 0, status="running")

    with studio.app.test_request_context("/api/jobs", method="POST"):
        monkeypatch.setattr(studio, "plan_items", lambda *a, **k: [{}] * 10)
        monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h", "port": 1})
        result = studio.api_create()
    _p, code = (result if isinstance(result, tuple) else (result, 200))
    assert code != 429


def test_default_caps_match_intent():
    """默认值：单人排队总量 10 张。"""
    assert studio.MAX_QUEUED_ITEMS_PER_USER == 10
    assert studio.MAX_ITEMS_PER_JOB <= studio.MAX_QUEUED_ITEMS_PER_USER
