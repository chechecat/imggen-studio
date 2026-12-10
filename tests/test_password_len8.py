"""密码门槛从 10 位降到 8 位后，必须补上的规则。

背景（真实事故）：门槛是 10 位时，`abc12345` 这种 8 位密码会被长度挡掉。
改成 8 位后它直接通过了 —— 而它在公开泄露库里排前列。
所以「放宽长度」必须同时「加强模式识别」，否则等于把门开得更大。

这里钉住三类：
1. 边界：7 位拒绝、8 位通过；
2. 连续字符：qwer1234 / 1234abcd / asdfghjk / 12345678a；
3. 弱片段拼接：abc12345 / admin888 / guest888；
4. 不能误伤正常密码：mint2024teal / Sunset-Pine-4a2 / abcd2024xyz。
"""
import pytest

import user_system as us


# ---------- 边界 ----------

def test_seven_chars_rejected():
    assert "至少 8 位" in us.password_problem("Ab3-x9z", "u@example.invalid")


def test_eight_chars_accepted():
    for pwd in ("Ab3-x9zw", "Zq7-mint", "Tp9#kvLm"):
        assert len(pwd) == 8
        assert us.password_problem(pwd, "u@example.invalid") == "", pwd


def test_min_length_constant_is_8():
    assert us.PASSWORD_MIN_LEN == 8


# ---------- 连续字符 ----------

@pytest.mark.parametrize("pwd", [
    "qwer1234",     # 键盘行 + 数字序列
    "1234abcd",     # 数字序列 + 字母序列
    "asdfghjk",     # 键盘行
    "12345678a",    # 8 位数字序列 + 1 位尾巴
    "qwe123asd",    # 键盘片段 + 数字 + 键盘片段
    "guest888",     # 弱词 + 重复数字
])
def test_sequential_patterns_rejected(pwd):
    assert us.password_problem(pwd, "u@example.invalid") != "", pwd


# ---------- 弱片段拼接 ----------

@pytest.mark.parametrize("pwd", [
    "abc12345",
    "admin888",
    "root1234",
    "test1234",
    "abcd1234",
])
def test_weak_token_combinations_rejected(pwd):
    assert us.password_problem(pwd, "u@example.invalid") != "", pwd


# ---------- 不能误伤 ----------

@pytest.mark.parametrize("pwd", [
    "mint2024teal",
    "abcd2024xyz",     # 有字母序列片段，但整体是杂乱组合
    "Sunset-Pine-4a2",
    "blue7chair",
    "Teal-Moss-71",
    "Quartz-Mint-3b8z",
])
def test_normal_passwords_still_accepted(pwd):
    assert us.password_problem(pwd, "u@example.invalid") == "", pwd


# ---------- 原有规则没被破坏 ----------

def test_existing_rules_still_apply():
    assert "全是数字" in us.password_problem("9471293846")
    assert "重复字符" in us.password_problem("aaaaaaaa")
    assert "太常见" in us.password_problem("password1")
    assert "邮箱或昵称" in us.password_problem("alice2024x", "alice@example.invalid")


def test_too_long_still_rejected():
    assert "最多" in us.password_problem("a" * (us.PASSWORD_MAX_LEN + 1))


def test_long_password_with_abc_is_fine():
    """长密码里出现 abc 很自然，不能因为含 abc 就拒。"""
    assert us.password_problem("abc" + "Xk9-mint-teal-q7") == ""


def test_only_short_passwords_get_token_decomposition():
    """片段拆解只对 <=12 位生效，避免长密码被过度拦截。"""
    long_pwd = "abc" + "1" * 2 + "defghijk" + "m9"
    assert len(long_pwd) > 12
    assert us._is_all_weak_tokens(long_pwd) is False
