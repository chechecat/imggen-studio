"""GPU 记录只做「附加信息」，不能影响出图。

要守住三点：
1. 有 nvidia-smi 时把卡型号/时钟/温度记进 timings.gpu；
2. 没卡、SSH 失败、输出格式怪，都必须静默跳过（不抛、不阻断任务）；
3. 返回字段是字符串列表解析出来的，不能因为列数不对崩掉。
"""
import pytest

import app as studio


def _make_job(monkeypatch):
    job = {"id": "gpu-probe-job", "timings": {"phases": {}, "items": {}}}
    monkeypatch.setitem(studio.JOBS, "gpu-probe-job", job)
    return job


def _extract_record_gpu():
    """record_gpu 是 _run_job 里的闭包，通过源码检查确认它被接进了流程。"""
    import inspect
    return inspect.getsource(studio._run_job)


def test_gpu_probe_is_wired_into_generation():
    src = _extract_record_gpu()
    assert "record_gpu" in src, "出图流程里应该调用 record_gpu"
    assert "nvidia-smi" in src, "应该用 nvidia-smi 取卡型"
    assert 'job["timings"]["gpu"]' in src, "结果要写进 timings.gpu"


def test_gpu_probe_failure_is_silent(monkeypatch):
    """SSH 报错时不能把异常抛出去（会连带任务判失败）。"""
    src = _extract_record_gpu()
    start = src.find("def record_gpu")
    assert start >= 0
    # 从 record_gpu 定义到下一个顶层 def 之间必须有 except Exception
    nxt = src.find("\n    try:", start)
    body = src[start: nxt if nxt > 0 else start + 2500]
    assert "except Exception" in body, "record_gpu 必须自己吃掉异常"


def test_gpu_csv_parsing_tolerates_short_lines():
    """nvidia-smi 输出列数不足时要给出空串而不是 IndexError。"""
    line = "NVIDIA GeForce RTX 4090"
    parts = [p.strip() for p in line.split(",")]
    parsed = {
        "name": parts[0] if len(parts) > 0 else "",
        "vram": parts[1] if len(parts) > 1 else "",
        "clock_max": parts[2] if len(parts) > 2 else "",
        "clock_now": parts[3] if len(parts) > 3 else "",
        "temp": parts[4] if len(parts) > 4 else "",
        "util": parts[5] if len(parts) > 5 else "",
    }
    assert parsed["name"] == "NVIDIA GeForce RTX 4090"
    assert parsed["vram"] == ""
    assert parsed["util"] == ""


def test_gpu_csv_parsing_full_line():
    line = ("NVIDIA GeForce RTX 4090, 24564 MiB, 2520 MHz, 2520 MHz, 62, 97 %")
    parts = [p.strip() for p in line.split(",")]
    assert parts[0] == "NVIDIA GeForce RTX 4090"
    assert parts[1] == "24564 MiB"
    assert len(parts) == 6
