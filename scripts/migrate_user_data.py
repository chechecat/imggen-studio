#!/usr/bin/env python3
"""Back up existing data and attach legacy jobs/materials to an admin user."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from user_system import UserStore  # noqa: E402

DATA = ROOT / "data"
BACKUP = DATA / f"backup_user_migration_{int(time.time())}"


def backup() -> None:
    BACKUP.mkdir(parents=True, exist_ok=True)
    for rel in ("jobs.json", "prompt_meta.json", "app.db", "pose_zh.json", "portrait_zh.json", "ref_costumes/metadata.json"):
        src = DATA / rel
        if src.is_file():
            dst = BACKUP / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for name in ("ref_poses", "ref_portraits", "ref_costumes"):
        src = DATA / name
        if src.is_dir():
            shutil.copytree(src, BACKUP / name, dirs_exist_ok=True)
    print(f"backup: {BACKUP}")


def main() -> int:
    email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not email or len(password) < 8:
        print("请先设置 ADMIN_EMAIL 和至少 8 位的 ADMIN_PASSWORD", file=sys.stderr)
        return 2

    backup()
    store = UserStore(DATA / "app.db")
    store.init_db()
    admin = store.get_user_by_email(email)
    if not admin:
        admin = store.create_user(email, password, "管理员", role="admin", status="active", adult_allowed=1)
    admin_id = admin["id"]
    store.set_adult_allowed(admin_id, True)

    jobs_path = DATA / "jobs.json"
    jobs = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.exists() else {}
    if isinstance(jobs, list):
        jobs = {str(job.get("id")): job for job in jobs if isinstance(job, dict)}
    for job in jobs.values():
        job.setdefault("owner_id", admin_id)
    jobs_path.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")

    meta_path = DATA / "prompt_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    for entry in meta.values():
        entry.setdefault("owner_id", None)
        entry.setdefault("visibility", "public")
    if meta:
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"migrated {len(jobs)} jobs and {len(meta)} prompts to admin {email}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
