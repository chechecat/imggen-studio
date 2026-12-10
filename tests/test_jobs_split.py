"""jobs.json 拆分：活跃/冻结分开写。

实测依据（2026-12-10，1094 任务）：
- 全量序列化 84ms + 写盘 22ms，且 json.dumps 在 JOBS_LOCK 内 → 阻塞 /api/jobs 轮询
- 近 24h 只有 43 个任务（0.11MB），其余早已冻结

所以按 6 小时窗口拆两个文件。必须守住：
1. 读回时两文件合并，热文件优先（同 id 以热为准）
2. 老的单文件 jobs.json 能被完整读入（迁移兼容）
3. 归档集合没变时不重写冷文件（这是省时间的关键）
4. 有新任务被冻结时冷文件要更新
5. 无时间戳的任务保守算活跃，不能误归档
"""
import json
import time
from datetime import datetime, timedelta

import pytest


@pytest.fixture
def studio(tmp_path, monkeypatch):
    import app as studio_mod
    monkeypatch.setattr(studio_mod, "JOBS_FILE", tmp_path / "jobs.json")
    monkeypatch.setattr(studio_mod, "JOBS_ARCHIVE_FILE", tmp_path / "jobs-archive.json")
    monkeypatch.setattr(studio_mod, "JOBS", {})
    monkeypatch.setattr(studio_mod, "_JOBS_ARCHIVE_STATE", {"ids": None})
    monkeypatch.setattr(studio_mod, "_JOBS_PENDING", {"dirty": False, "timer": None})
    return studio_mod


def make_job(job_id, hours_ago=0.0, status="done"):
    ts = (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    return {"id": job_id, "created": ts, "finished_at": ts, "status": status,
            "total": 1, "done": 1, "failed": 0, "items": []}


# ---------- 分类 ----------

def test_recent_job_is_hot(studio):
    job = make_job("a", hours_ago=1)
    assert studio._job_is_hot(job, time.time()) is True


def test_old_done_job_is_cold(studio):
    job = make_job("b", hours_ago=48)
    assert studio._job_is_hot(job, time.time()) is False


def test_running_job_is_hot_regardless_of_age(studio):
    job = make_job("c", hours_ago=48, status="running")
    assert studio._job_is_hot(job, time.time()) is True


def test_queued_job_is_hot(studio):
    job = make_job("d", hours_ago=48, status="queued")
    assert studio._job_is_hot(job, time.time()) is True


def test_job_without_timestamp_is_hot(studio):
    """没时间戳的保守算活跃，宁可多写也不能把还在用的任务归档。"""
    job = {"id": "e", "status": "done", "items": []}
    assert studio._job_is_hot(job, time.time()) is True


def test_split_partitions_by_window(studio):
    studio.JOBS.update({
        "hot": make_job("hot", hours_ago=1),
        "cold": make_job("cold", hours_ago=48),
    })
    hot, cold = studio._split_jobs(time.time())
    assert list(hot) == ["hot"]
    assert list(cold) == ["cold"]


# ---------- 落盘行为 ----------

def test_flush_writes_hot_file_small(studio):
    studio.JOBS.update({
        "hot": make_job("hot", hours_ago=1),
        "cold": make_job("cold", hours_ago=48),
    })
    studio._flush_jobs()
    hot_data = json.loads(studio.JOBS_FILE.read_text(encoding="utf-8"))
    cold_data = json.loads(studio.JOBS_ARCHIVE_FILE.read_text(encoding="utf-8"))
    assert list(hot_data) == ["hot"]
    assert list(cold_data) == ["cold"]


def test_archive_not_rewritten_when_unchanged(studio, monkeypatch):
    """归档集合没变时不应重写冷文件 —— 这是性能收益的关键。"""
    studio.JOBS.update({"cold": make_job("cold", hours_ago=48)})
    studio._flush_jobs()
    first = studio.JOBS_ARCHIVE_FILE.stat().st_mtime_ns

    writes = []
    real = studio._write_json_atomic

    def spy(path, payload):
        writes.append(path.name)
        return real(path, payload)

    monkeypatch.setattr(studio, "_write_json_atomic", spy)
    time.sleep(0.01)
    studio.JOBS["hot"] = make_job("hot", hours_ago=0)
    studio._flush_jobs()

    assert "jobs-archive.json" not in writes, "归档没变却重写了"
    assert "jobs.json" in writes


def test_archive_rewritten_when_new_job_freezes(studio):
    studio.JOBS.update({"cold": make_job("cold", hours_ago=48)})
    studio._flush_jobs()
    studio.JOBS["newcold"] = make_job("newcold", hours_ago=48)
    studio._flush_jobs()
    cold_data = json.loads(studio.JOBS_ARCHIVE_FILE.read_text(encoding="utf-8"))
    assert set(cold_data) == {"cold", "newcold"}


def test_job_moves_from_hot_to_cold(studio):
    studio.JOBS["x"] = make_job("x", hours_ago=1)
    studio._flush_jobs()
    assert "x" in json.loads(studio.JOBS_FILE.read_text(encoding="utf-8"))

    # 时间推后 48 小时，同一任务应转为冷
    studio.JOBS["x"]["finished_at"] = (
        datetime.now() - timedelta(hours=48)).isoformat(timespec="seconds")
    studio._flush_jobs()
    hot = json.loads(studio.JOBS_FILE.read_text(encoding="utf-8"))
    cold = json.loads(studio.JOBS_ARCHIVE_FILE.read_text(encoding="utf-8"))
    assert "x" not in hot
    assert "x" in cold


# ---------- 读回 ----------

def test_load_merges_both_files(studio, tmp_path):
    (tmp_path / "jobs.json").write_text(
        json.dumps({"hot": make_job("hot")}), encoding="utf-8")
    (tmp_path / "jobs-archive.json").write_text(
        json.dumps({"cold": make_job("cold", hours_ago=48)}), encoding="utf-8")
    studio._load_jobs()
    assert set(studio.JOBS) == {"hot", "cold"}


def test_hot_file_wins_on_duplicate_id(studio, tmp_path):
    (tmp_path / "jobs.json").write_text(
        json.dumps({"dup": {"id": "dup", "status": "done", "items": [], "hot": True}}),
        encoding="utf-8")
    (tmp_path / "jobs-archive.json").write_text(
        json.dumps({"dup": {"id": "dup", "status": "running", "items": [], "hot": False}}),
        encoding="utf-8")
    studio._load_jobs()
    assert studio.JOBS["dup"]["hot"] is True


def test_legacy_single_file_still_loads(studio, tmp_path):
    """迁移前的单文件只有 jobs.json，内容不会被拆散丢任务。"""
    legacy = {"a": make_job("a", hours_ago=48), "b": make_job("b", hours_ago=1)}
    (tmp_path / "jobs.json").write_text(json.dumps(legacy), encoding="utf-8")
    studio._load_jobs()
    assert set(studio.JOBS) == {"a", "b"}


def test_missing_both_files_is_not_fatal(studio):
    studio._load_jobs()   # 不应抛异常
    assert studio.JOBS == {}


def test_corrupt_archive_does_not_block_hot(studio, tmp_path):
    (tmp_path / "jobs-archive.json").write_text("{ not json", encoding="utf-8")
    (tmp_path / "jobs.json").write_text(
        json.dumps({"hot": make_job("hot")}), encoding="utf-8")
    studio._load_jobs()
    assert "hot" in studio.JOBS
