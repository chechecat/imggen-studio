"""历史数据保留策略（默认只看不删）。

背景：jobs.json 1094 个任务 / 3.1MB，out/ 1006 个文件 / 133MB，都只增不减。
最老的任务是 2026-11-19。磁盘现在才用 18%，但这是无上限增长。

设计取舍：
- **默认 dry-run**：这个动作会永久删除用户的成品图，不能靠"应该没问题"。
- **只删超过 N 天的**：N 默认 90，可用 --days 覆盖。
- **先删文件再收记录**：文件删失败就保留记录，避免出现"记录在、图没了"。
- **不碰未完成任务**：queued/running 一律跳过。
- **归档到一个清单**：删了哪些、多少字节，写进日志，事后可追溯。

用法：
    python3 scripts/prune_history.py                    # 只看统计
    python3 scripts/prune_history.py --days 90 --apply  # 真的删
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

APP_DIR = Path("/srv/imggen")
JOBS_FILE = APP_DIR / "data" / "jobs.json"
OUT_DIR = APP_DIR / "out"
LOG_FILE = Path("/var/log/imggen-prune.log")


def job_timestamp(job: dict) -> datetime | None:
    """取任务的代表时间。优先 created，退回最早的 item 时间。"""
    for key in ("created", "finished_at", "started_at"):
        raw = job.get(key)
        if raw:
            try:
                return datetime.fromisoformat(str(raw))
            except ValueError:
                continue
    for item in job.get("items") or []:
        for key in ("finished_at", "started_at"):
            raw = item.get(key)
            if raw:
                try:
                    return datetime.fromisoformat(str(raw))
                except ValueError:
                    continue
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90, help="保留天数（默认 90）")
    ap.add_argument("--apply", action="store_true", help="真的删除；不加则只看")
    args = ap.parse_args()

    cutoff = datetime.now() - timedelta(days=args.days)
    print("保留策略：删除 %s 之前创建的记录（即 %d 天前）"
          % (cutoff.strftime("%Y-%m-%d %H:%M"), args.days))
    print("模式：%s\n" % ("实际删除" if args.apply else "只看不删（dry-run）"))

    jobs = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    print("当前任务总数：%d" % len(jobs))

    to_remove_ids: list[str] = []
    files_to_delete: list[Path] = []
    skipped_active = 0
    skipped_undated = 0
    bytes_total = 0
    by_month: dict[str, int] = {}

    for job_id, job in jobs.items():
        status = str(job.get("status") or "")
        if status in ("queued", "running"):
            skipped_active += 1
            continue
        ts = job_timestamp(job)
        if ts is None:
            skipped_undated += 1
            continue
        if ts >= cutoff:
            continue
        monthly = ts.strftime("%Y-%m")
        for item in job.get("items") or []:
            rel = item.get("file")
            if not rel:
                continue
            path = OUT_DIR / rel
            if path.is_file():
                size = path.stat().st_size
                files_to_delete.append(path)
                bytes_total += size
                by_month[monthly] = by_month.get(monthly, 0) + 1
        to_remove_ids.append(job_id)

    print("将删除任务：%d 个" % len(to_remove_ids))
    print("将删除文件：%d 个，共 %.1f MB" % (len(files_to_delete), bytes_total / 1024 / 1024))
    if skipped_active:
        print("跳过进行中任务：%d 个" % skipped_active)
    if skipped_undated:
        print("跳过无时间戳任务：%d 个" % skipped_undated)
    if by_month:
        print("\n按月份分布：")
        for month in sorted(by_month):
            print("  %s  %d 个文件" % (month, by_month[month]))

    if not args.apply:
        print("\n（dry-run，未做任何修改。加 --apply 才真的删）")
        return 0

    if not to_remove_ids:
        print("\n没有需要删除的内容。")
        return 0

    # ---- 真的删 ----
    deleted_files = 0
    failed_files = 0
    for path in files_to_delete:
        try:
            path.unlink()
            deleted_files += 1
        except OSError as exc:
            failed_files += 1
            print("  删除失败 %s: %s" % (path, exc), file=sys.stderr)

    # 清理空的任务目录
    removed_dirs = 0
    for job_id in to_remove_ids:
        d = OUT_DIR / job_id
        if d.is_dir():
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    removed_dirs += 1
            except OSError:
                pass

    # 只移除"文件都处理完了"的任务；有失败文件就保留记录，避免图上记录在
    removed_jobs = 0
    for job_id in to_remove_ids:
        job = jobs.get(job_id) or {}
        remaining = []
        for item in job.get("items") or []:
            rel = item.get("file")
            if rel and (OUT_DIR / rel).is_file():
                remaining.append(item)
        if remaining:
            job["items"] = remaining
            job["total"] = len(remaining)
            job["done"] = sum(1 for it in remaining if it.get("status") == "done")
        else:
            jobs.pop(job_id, None)
            removed_jobs += 1

    tmp = JOBS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    tmp.replace(JOBS_FILE)

    summary = (f"{datetime.now():%Y-%m-%d %H:%M:%S} prune days={args.days} "
               f"jobs_removed={removed_jobs} files_deleted={deleted_files} "
               f"files_failed={failed_files} bytes={bytes_total} dirs={removed_dirs}")
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(summary + "\n")
    except OSError:
        pass
    print("\n" + summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
