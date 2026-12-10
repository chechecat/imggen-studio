"""历史页的「已统计 N 张」统计不能跨用户泄露。

原来 /api/timings/stats 是全站聚合：任何登录用户都能看到平台一共生成过多少张、
每条路线的平均耗时，recent 里还带着别人的 job_id。改造后普通用户只看自己的，
管理员才看全量。
"""
import json

import pytest

import app as studio

ADMIN = {"id": 1, "role": "admin"}
ALICE = {"id": 2, "role": "user"}
BOB = {"id": 3, "role": "user"}


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    recs = [
        {"job_id": "job-a", "owner_id": 2, "route": "edit", "steps": 4,
         "items_done": {"0": 25.0}},
        {"job_id": "job-b", "owner_id": 3, "route": "edit", "steps": 4,
         "items_done": {"0": 41.0}},
        # 改造前写下的老记录：没有 owner_id，只能靠 JOBS 反查
        {"job_id": "job-c", "route": "compose_none", "steps": 4,
         "items_done": {"0": 19.0}},
        # JOBS 里已经没了的历史任务：归属未知 → 不能算给普通用户
        {"job_id": "job-gone", "route": "edit", "steps": 4,
         "items_done": {"0": 30.0}},
    ]
    f.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "JOBS", {
        "job-a": {"id": "job-a", "owner_id": 2, "route": "edit", "params": {}, "items": []},
        "job-b": {"id": "job-b", "owner_id": 3, "route": "edit", "params": {}, "items": []},
        "job-c": {"id": "job-c", "owner_id": 3, "route": "compose_none",
                  "params": {}, "items": []},
    })
    return f


def _stats(monkeypatch, user):
    class G:
        pass
    g = G()
    g.user = user
    monkeypatch.setattr(studio, "g", g)
    with studio.app.test_request_context("/api/timings/stats"):
        return studio.api_timing_stats().get_json()


def test_user_only_sees_own_records(monkeypatch):
    data = _stats(monkeypatch, ALICE)
    assert data["scope"] == "self"
    assert data["overall"]["count"] == 1
    assert data["overall"]["avg"] == 25.0
    assert [r["job_id"] for r in data["recent"]] == ["job-a"]
    assert [r["route"] for r in data["by_route"]] == ["edit"]


def test_legacy_record_inherits_owner_from_jobs(monkeypatch):
    """老记录没 owner_id，但 JOBS 里还留着归属，就应当算给那个人。"""
    data = _stats(monkeypatch, BOB)
    assert data["overall"]["count"] == 2
    assert sorted(r["job_id"] for r in data["recent"]) == ["job-b", "job-c"]


def test_unknown_owner_is_not_counted_for_users(monkeypatch):
    """归属查不到（任务已被清理）时，宁可少数，不能当成公共数据。"""
    assert _stats(monkeypatch, ALICE)["overall"]["count"] == 1
    assert _stats(monkeypatch, BOB)["overall"]["count"] == 2


def test_admin_still_sees_everything(monkeypatch):
    data = _stats(monkeypatch, ADMIN)
    assert data["scope"] == "all"
    assert data["overall"]["count"] == 4
    assert len(data["recent"]) == 4


def test_user_without_records_gets_empty_stats(monkeypatch):
    data = _stats(monkeypatch, {"id": 99, "role": "user"})
    assert data["overall"] == {"count": 0}
    assert data["recent"] == []
    assert data["by_route"] == []


def test_new_timing_records_carry_owner(monkeypatch, tmp_path):
    """新记录必须带 owner_id，否则以后又要靠 JOBS 反查。"""
    f = tmp_path / "new.log"
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    job = {"id": "job-x", "owner_id": 7, "platform": "autodl", "route": "edit",
           "mode": "edit", "params": {}, "timings": {"total": 26.0, "items": {"0": 25.0}},
           "items": [{"idx": 0, "status": "done", "gen_seconds": 25.0}], "done": 1, "failed": 0}
    studio._log_timing(job)
    rec = json.loads(f.read_text(encoding="utf-8").splitlines()[0])
    assert rec["owner_id"] == 7
    assert rec["platform"] == "autodl"
