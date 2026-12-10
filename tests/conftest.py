"""测试间共享的清理。

`_ATTEMPTS` 是进程级内存限流表（登录 10 次/分、注册 5 次/分）。
它不随测试隔离，跑全量时注册次数一累计就会让后面的 register 全部 429 —— 
单个文件跑得通、全量跑挂，就是它的表现。

另外：test_app_login / test_adult_ack 会往真实 USER_STORE 里建账号（它们必须走
真实主应用）。邮箱带唯一后缀所以不会冲突，但不清理就会每跑一次涨几十条。
这里在会话结束时按精确模式删掉，模式很窄，不会误删真实账号。
"""
import re

import pytest

import user_system as us


@pytest.fixture(autouse=True)
def reset_rate_limits():
    us._ATTEMPTS.clear()
    yield
    us._ATTEMPTS.clear()


# 只匹配测试自己造的邮箱，且要求精确形状
_TEST_EMAIL = re.compile(
    r"^(admin|ui|quota|ack|seen|plan|weak|strong|short|legacy)-[0-9a-f]{8,10}@example\.(com|invalid)$"
    r"|^(plain|lock|ok|victim|other|old|c|r|v|n|m|s|u|o|a|b|q|aq|sp|cp|cp2|adm|tgt|nobody)@example\.invalid$"
)


def pytest_sessionfinish(session, exitstatus):
    """测试跑完后清掉真实库里的测试账号。

    不 import app —— app.py 在导入时就会调 _start_recovery()（会去连 AutoDL），
    在 sessionfinish 阶段做这件事可能挂住或报错。直接用 sqlite3 操作库文件。
    """
    import sqlite3
    from pathlib import Path

    db = Path(__file__).resolve().parent.parent / "data" / "app.db"
    if not db.exists():
        return
    try:
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT id, email FROM users").fetchall()
        ids = [r["id"] for r in rows if _TEST_EMAIL.match(r["email"])]
        if ids:
            con.executemany("DELETE FROM sessions WHERE user_id=?", [(i,) for i in ids])
            con.executemany("DELETE FROM users WHERE id=?", [(i,) for i in ids])
            con.execute("DELETE FROM auth_throttle")
            con.commit()
        con.close()
    except Exception:  # noqa: BLE001
        pass
