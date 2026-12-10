"""测试间共享的清理。

`_ATTEMPTS` 是进程级内存限流表（登录 10 次/分、注册 5 次/分）。
它不随测试隔离，跑全量时注册次数一累计就会让后面的 register 全部 429 —— 
单个文件跑得通、全量跑挂，就是它的表现。
"""
import pytest

import user_system as us


@pytest.fixture(autouse=True)
def reset_rate_limits():
    us._ATTEMPTS.clear()
    yield
    us._ATTEMPTS.clear()
