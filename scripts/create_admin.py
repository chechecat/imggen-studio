#!/usr/bin/env python3
"""创建或重置管理员账号。

为什么需要这个：管理员凭据原本放在 `/root/imggen/.env` 的
ADMIN_EMAIL / ADMIN_PASSWORD 里，由 _bootstrap_admin() 在启动时建号。
那份明文密码等于把管理员权限写在磁盘上，所以从 .env 里删掉了。

删掉之后仍然需要一条「万一管理员账号丢了怎么办」的退路 —— 这就是本脚本。
它必须在本机 shell 执行（不经过 HTTP），所以不构成远程攻击面。

用法：
    /root/venv/bin/python scripts/create_admin.py                      # 交互输入
    /root/venv/bin/python scripts/create_admin.py --email a@b.c --reset # 重置指定账号密码
"""
from __future__ import annotations

import argparse
import getpass
import secrets
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))

from user_system import UserStore, password_problem  # noqa: E402


def read_password(prompt: str) -> str:
    while True:
        first = getpass.getpass(prompt)
        if password_problem(first):
            print("  密码不合格：", password_problem(first))
            continue
        if getpass.getpass("再输一次：") != first:
            print("  两次不一致")
            continue
        return first


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", default="")
    ap.add_argument("--reset", action="store_true", help="账号已存在时重置其密码")
    ap.add_argument("--generate", action="store_true", help="自动生成强密码并打印一次")
    args = ap.parse_args()

    store = UserStore(APP_DIR / "data" / "app.db")
    store.init_db()

    email = (args.email or input("管理员邮箱：")).strip().lower()
    if "@" not in email:
        print("邮箱不合法")
        return 1

    existing = store.get_user_by_email(email)
    if existing and not args.reset:
        print("该邮箱已存在。要改密码请加 --reset")
        return 1

    if args.generate:
        alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        password = "-".join("".join(secrets.choice(alphabet) for _ in range(4))
                            for _ in range(4))
        print("生成的密码（只显示这一次）：", password)
    else:
        password = read_password("新密码：")

    if existing:
        store.set_password(existing["id"], password)
        # 改密码后所有会话失效：管理员密码重置通常意味着「可能泄露了」
        store.delete_user_sessions(existing["id"])
        print("已重置密码，并踢掉该账号全部会话")
    else:
        user = store.create_user(email, password, "管理员", role="admin",
                                 status="active", adult_allowed=1)
        print("已创建管理员：%s (id=%s)" % (user["email"], user.get("uid")))

    print("验证登录：", "OK" if store.authenticate(email, password) else "失败")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
