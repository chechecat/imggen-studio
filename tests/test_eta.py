"""生成耗时预估。

历史数据里同一配置最快 23 秒、最慢 113 秒（4 倍），所以只给区间、
样本不足时干脆不显示——给个过度自信的数字比不给更糟。
"""
import json
from datetime import datetime, timedelta

import pytest

import app as studio


def _write(path, records):
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def reset_cache(monkeypatch):
    monkeypatch.setattr(studio, "_ETA_CACHE", {"stamp": None, "at": 0.0, "buckets": {}})


def _rows(route="edit", steps=4, totals=None, extra=None):
    totals = totals or []
    rows = [{"route": route, "steps": steps, "total": t, "failed": 0,
             "items_done": {"0": 1.0}} for t in totals]
    return rows + (extra or [])


def test_buckets_group_by_route_and_steps(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0, 26.0])
           + _rows(steps=20, totals=[63.0])
           + _rows(route="compose_none", totals=[19.4]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    b = studio._eta_buckets()
    assert b["edit|4"] == [25.0, 26.0]
    assert b["edit|20"] == [63.0]
    assert b["compose_none|4"] == [19.4]


def test_failed_and_zero_records_are_ignored(monkeypatch, tmp_path):
    """失败任务的 total 是中断时刻；done=0 的脏记录也没参考价值。"""
    f = tmp_path / "timings.log"
    good = {"route": "edit", "steps": 4, "total": 25.0, "failed": 0,
            "items_done": {"0": 1.0}}
    _write(f, [good,
               {"route": "edit", "steps": 4, "total": 3.0, "failed": 1,
                "items_done": {"0": 1.0}},
               {"route": "edit", "steps": 4, "total": 45.8, "failed": 0,
                "items_done": {}},          # 脏记录：没算出任何图
               {"route": "edit", "steps": 4, "total": 0, "items_done": {"0": 1.0}},
               {"route": "edit", "steps": 4}])
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    assert studio._eta_buckets()["edit|4"] == [25.0]


def test_only_recent_samples_are_used(monkeypatch, tmp_path):
    """WebP 改动前取图要 70 秒，历史里因此并存 96 秒和 25 秒两个档位。

    全量平均会给出谁都不符合的数字，所以每个桶只取最近 N 次。
    """
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[110.0, 112.0, 108.0, 25.0, 26.0, 24.0]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "ETA_WINDOW", 3)

    assert studio._eta_buckets()["edit|4"] == [25.0, 26.0, 24.0]


def test_old_regime_samples_are_dropped(monkeypatch, tmp_path):
    """真实数据形状：最近 4 次 25–37 秒，之前是 81–155 秒的旧档位。

    光靠“取最近 N 次”不够（N 稍大旧档位就回来了），
    要用相对准则：比最近 3 次中位数慢 2.5 倍的一律当旧档位。
    """
    f = tmp_path / "timings.log"
    old = [81.3, 118.3, 104.6, 124.0, 112.4, 155.7]
    new = [37.2, 25.2, 25.5, 30.5]
    _write(f, _rows(totals=old + new))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "ETA_WINDOW", 8)
    monkeypatch.setattr(studio, "ETA_OUTLIER_FACTOR", 2.5)

    kept = studio._recent_samples(studio._eta_buckets()["edit|4"])
    assert sorted(kept) == [25.2, 25.5, 30.5, 37.2]

    est = studio._eta_estimate({"status": "running", "route": "edit",
                                "params": {"steps": 4}})
    assert est["low"] >= 25.2 and est["high"] <= 37.2


def test_genuine_degradation_is_not_filtered_out(monkeypatch, tmp_path):
    """若整机真的变慢，最近 3 次也会变慢，不能把新数据当异常剔掉。"""
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0, 26.0, 200.0, 210.0, 205.0]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "ETA_WINDOW", 8)

    kept = studio._recent_samples(studio._eta_buckets()["edit|4"])
    assert sorted(kept) == [200.0, 205.0, 210.0]


def test_missing_steps_gets_its_own_bucket(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, [{"route": "edit", "steps": None, "total": 40.0, "failed": 0,
                "items_done": {"0": 1.0}}])
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    assert studio._eta_buckets() == {"edit|?": [40.0]}


def test_cache_is_reused_until_file_changes(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    first = studio._eta_buckets()
    first["edit|4"].append(999.0)          # 改调用方拿到的那份，不能污染缓存
    assert studio._eta_buckets()["edit|4"] == [25.0]

    _write(f, _rows(totals=[25.0, 30.0]))  # 文件变了 → 必须重读
    assert sorted(studio._eta_buckets()["edit|4"]) == [25.0, 30.0]


def test_no_estimate_when_not_enough_samples(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0, 26.0]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "ETA_MIN_SAMPLES", 3)

    job = {"status": "running", "route": "edit", "params": {"steps": 4}}
    assert studio._eta_estimate(job) is None


def test_no_estimate_for_finished_jobs(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0] * 10))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    for status in ("done", "failed", "queued", "canceled"):
        assert studio._eta_estimate(
            {"status": status, "route": "edit", "params": {"steps": 4}}) is None


def test_estimate_is_an_ordered_range(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[23.0, 24.0, 25.0, 26.0, 28.0, 30.0, 33.0, 40.0]))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    monkeypatch.setattr(studio, "ETA_MIN_SAMPLES", 3)

    est = studio._eta_estimate({"status": "running", "route": "edit", "params": {"steps": 4}})
    assert est["low"] <= est["median"] <= est["high"]
    assert est["low"] >= 23.0 and est["high"] <= 40.0


def test_elapsed_comes_from_generation_start_not_submit(monkeypatch, tmp_path):
    """已用时要按生成起点算：排队时间不该扣在剩余时间里。"""
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0] * 6))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)
    started = (datetime.now() - timedelta(seconds=12)).isoformat(timespec="seconds")

    est = studio._eta_estimate({"status": "running", "route": "edit",
                                "params": {"steps": 4}, "gen_started_at": started})
    assert 11 <= est["elapsed"] <= 14


def test_elapsed_absent_when_start_missing_or_broken(monkeypatch, tmp_path):
    f = tmp_path / "timings.log"
    _write(f, _rows(totals=[25.0] * 6))
    monkeypatch.setattr(studio, "TIMINGS_FILE", f)

    base = {"status": "running", "route": "edit", "params": {"steps": 4}}
    assert "elapsed" not in studio._eta_estimate(base)
    assert "elapsed" not in studio._eta_estimate({**base, "gen_started_at": "not-a-time"})


def test_public_exposes_eta(monkeypatch):
    monkeypatch.setattr(studio, "_eta_estimate", lambda job: {"low": 20.0, "high": 40.0})
    job = {"id": "j1", "status": "running", "error": None, "total": 1, "done": 0,
           "failed": 0, "created": "2026-12-10T02:00:00", "items": []}
    assert studio._public(job)["eta"] == {"low": 20.0, "high": 40.0}
