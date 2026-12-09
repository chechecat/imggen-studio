"""重启后的中断恢复。

57 个历史失败里有 21 个是「服务重启，任务中断」（37%）——老逻辑一看到
running + 本地没图就直接判 failed，而 GPU 可能已经算完了。

现在的顺序必须是：远端有产物 → 取回；进程还活着 → 等；都没有 → 重跑一次 → 才判失败。
"""
import pytest

import app as studio


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """把 JOBS / OUT_DIR 换成临时对象，别碰真实数据。"""
    jobs = {}
    monkeypatch.setattr(studio, "JOBS", jobs)
    monkeypatch.setattr(studio, "OUT_DIR", tmp_path / "out")
    (tmp_path / "out").mkdir()
    monkeypatch.setattr(studio, "_save_jobs", lambda: None)
    monkeypatch.setattr(studio, "_log_timing", lambda job: None)
    monkeypatch.setattr(studio, "_job_backend", lambda job: ("gpu.example", 22))
    return jobs, tmp_path


def _job(job_id="j1", status="running", items=1):
    return {
        "id": job_id, "platform": "autodl", "instance": "gpu.example:22",
        "route": "edit", "status": status, "params": {},
        "items": [{"idx": i, "status": "running" if i == 0 else "pending"} for i in range(items)],
        "done": 0, "failed": 0,
    }


def test_load_marks_recovery_instead_of_failing(monkeypatch, tmp_path):
    """重启时 running + 本地无图，不能直接判 failed。"""
    monkeypatch.setattr(studio, "OUT_DIR", tmp_path / "out")
    (tmp_path / "out").mkdir()
    monkeypatch.setattr(studio, "_default_owner_id", lambda: None)

    job = _job()
    monkeypatch.setattr(studio, "JOBS", {"j1": job})
    # _load_jobs 会读文件；这里给它一个只含该任务的 jobs.json
    jobs_file = tmp_path / "jobs.json"
    jobs_file.write_text('{"j1": {"id": "j1", "status": "running", "items": [{"idx": 0, "status": "running"}]}}',
                         encoding="utf-8")
    monkeypatch.setattr(studio, "JOBS_FILE", jobs_file)
    monkeypatch.setattr(studio, "JOBS", {})

    studio._load_jobs()

    loaded = studio.JOBS["j1"]
    assert loaded["status"] == "running"          # 保持 running，前端仍显示在跑
    assert loaded.get("needs_recovery") is True
    assert loaded.get("error") is None            # 不能贴「任务中断」
    assert loaded["recovery_attempts"] == 0


def test_remote_output_is_fetched_not_regenerated(isolated, monkeypatch):
    """远端已有产物时必须直接取回，绝不重跑生成。"""
    jobs, tmp_path = isolated
    generated = []
    monkeypatch.setattr(studio, "_ssh", lambda *a, **k: (0, "00.png\n00.webp\n", ""))
    monkeypatch.setattr(studio, "_run_detached",
                        lambda *a, **k: generated.append(1) or (0, ""))

    def fake_fetch(job, idx, host, port, py=None, batch=1):
        p = tmp_path / "out" / job["id"] / "00.webp"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"img")
        return p

    monkeypatch.setattr(studio, "_fetch_outputs", fake_fetch)
    job = _job()
    jobs["j1"] = job

    studio._recover_one(job)

    assert job["status"] == "done"
    assert job["items"][0]["status"] == "done"
    assert job["items"][0]["file"] == "j1/00.webp"
    assert not generated, "有产物就不该重新生成"


def test_missing_output_requeues_once_then_fails(isolated, monkeypatch):
    """既没产物也没进程：重跑一次；第二次才判失败。"""
    jobs, _ = isolated
    monkeypatch.setattr(studio, "_ssh", lambda *a, **k: (0, "", ""))
    monkeypatch.setattr(studio, "_remote_gen_alive", lambda h, p, t: False)
    enqueued = []
    monkeypatch.setattr(studio, "_enqueue_generation", lambda job: enqueued.append(job["id"]))

    job = _job()
    jobs["j1"] = job

    studio._recover_one(job)          # 第 1 次：重排
    assert job["status"] == "queued"
    assert job["recovery_attempts"] == 1
    assert enqueued == ["j1"]

    job["status"] = "running"
    job["needs_recovery"] = True
    studio._recover_one(job)          # 第 2 次：放弃
    assert job["status"] == "failed"
    assert job["recovery_attempts"] == 2
    assert "任务中断" in job["error"]
    assert job["items"][0]["status"] == "failed"


def test_live_process_is_awaited_then_collected(isolated, monkeypatch):
    """进程还活着：只等它的 .done，不重启、不重复生成。"""
    jobs, tmp_path = isolated
    calls = {"ls": 0}

    def fake_ssh(host, port, cmd, timeout=45):
        if "/out" in cmd:
            calls["ls"] += 1
            # 第一次查：还没产物；等完之后再查：有产物了
            return 0, ("" if calls["ls"] == 1 else "00.png\n"), ""
        return 0, "", ""

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "_remote_gen_alive", lambda h, p, t: True)
    waited = []
    monkeypatch.setattr(studio, "_run_detached_wait",
                        lambda *a, **k: waited.append(1))
    monkeypatch.setattr(studio, "_fetch_outputs",
                        lambda job, idx, *a, **k: tmp_path / "x.webp")

    job = _job()
    jobs["j1"] = job
    studio._recover_one(job)

    assert waited == [1], "有活进程就得先等它，而不是重跑"
    assert job["status"] == "done"


def test_recovery_thread_only_runs_when_needed(monkeypatch):
    monkeypatch.setattr(studio, "JOBS", {"a": {"id": "a", "status": "done"}})
    started = []
    monkeypatch.setattr(studio.threading, "Thread",
                        lambda **kw: type("T", (), {"start": lambda self: started.append(1)})())
    studio._start_recovery()
    assert started == []

    monkeypatch.setattr(studio, "JOBS",
                        {"b": {"id": "b", "status": "running", "needs_recovery": True}})
    studio._start_recovery()
    assert started == [1]
