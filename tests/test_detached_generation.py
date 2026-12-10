"""生成阶段改分离执行：把阻塞 SSH 调用换成「启动 → 轮询退出码标记」。

原来的写法是一次 timeout=1380 的阻塞 ssh。跨境链路抖一下 subprocess 返回非零，
任务就判失败，而 GPU 其实已经算完了——21 个历史失败任务属于这一类。

分离执行的关键约束：
1. 抖动只能损失一个轮询周期，不能判失败；
2. 超时必须明确报错，不能静默成功；
3. 取消语义不变（远端脚本查 .cancel 文件，与会话无关）。
"""
import subprocess

import pytest

import app as studio


class FakeSSH:
    """按命令内容模拟远端：启动 → RUNNING* → 退出码。"""

    def __init__(self, codes, launch_rc=0, jitter_at=None, log="ok"):
        self.codes = list(codes)
        self.launch_rc = launch_rc
        self.jitter_at = set(jitter_at or [])
        self.log = log
        self.commands = []
        self.polls = 0

    def __call__(self, host, port, cmd, timeout=45):
        self.commands.append(cmd)
        if "setsid nohup bash -c" in cmd:
            return self.launch_rc, "launched", "" if self.launch_rc == 0 else "boom"
        if "tail -c" in cmd:
            return 0, self.log, ""
        # 轮询
        self.polls += 1
        if self.polls in self.jitter_at:
            raise subprocess.TimeoutExpired(cmd, timeout)
        code = self.codes.pop(0) if self.codes else 0
        return 0, f"{code}\n", ""


def test_detached_launches_with_setsid_and_polls_for_exit_code(monkeypatch, tmp_path):
    fake = FakeSSH(codes=["RUNNING", "RUNNING", 0])
    monkeypatch.setattr(studio, "_ssh", fake)

    rc, log = studio._run_detached("gpu.example", 22, "python gen.py",
                                   "/root/jobs/abc", timeout=60, poll=0)

    assert rc == 0
    # 成功不拉日志：那段 tail 只给失败信息用，每次白花一个 SSH 往返。
    assert log == ""
    assert not any("tail -c" in c for c in fake.commands)
    launch = fake.commands[0]
    assert "setsid nohup bash -c" in launch
    assert "echo $? >" in launch          # 退出码必须落到标记文件
    assert "( python gen.py )" in launch  # 子 shell 包裹：命令自己 exit 也能拿到码
    assert "/root/jobs/abc/.done" in launch
    # & 只能绑定 setsid 这一条命令。写成 `a && b && setsid ... &` 时 & 作用于整条链，
    # ssh 会等命令跑完才返回，分离就白做了（实测 3 秒命令花了 5.3 秒）。
    assert "&& setsid" not in launch
    # 轮询次数 = 2 次 RUNNING + 1 次拿到退出码
    assert fake.polls == 3


def test_failure_still_fetches_remote_log(monkeypatch, tmp_path):
    """失败时必须把远端日志捞回来 —— 那是唯一能看出为什么失败的线索。"""
    fake = FakeSSH(codes=[7], log="Traceback: CUDA out of memory")
    monkeypatch.setattr(studio, "_ssh", fake)

    rc, log = studio._run_detached("gpu.example", 22, "python gen.py",
                                   "/root/jobs/abc", timeout=60, poll=0)

    assert rc == 7
    assert "CUDA out of memory" in log
    assert any("tail -c" in c for c in fake.commands)


def test_transient_ssh_failure_does_not_fail_the_job(monkeypatch, tmp_path):
    """链路抖动时那条轮询抛异常，必须继续问，而不是判失败。"""
    fake = FakeSSH(codes=["RUNNING", 0], jitter_at=[1, 2])
    monkeypatch.setattr(studio, "_ssh", fake)

    rc, _ = studio._run_detached("gpu.example", 22, "python gen.py",
                                 "/root/jobs/abc", timeout=60, poll=0)

    assert rc == 0
    assert fake.polls >= 4  # 2 次抖动 + 1 次 RUNNING + 1 次完成


def test_launch_failure_raises_with_backend_message(monkeypatch):
    fake = FakeSSH(codes=[], launch_rc=255)
    monkeypatch.setattr(studio, "_ssh", fake)

    with pytest.raises(RuntimeError) as err:
        studio._run_detached("gpu.example", 22, "python gen.py", "/root/jobs/abc",
                             timeout=60, poll=0)
    assert "无法在生成后端启动任务" in str(err.value)
    assert "boom" in str(err.value)


def test_launch_timeout_becomes_readable_error(monkeypatch):
    def fake(host, port, cmd, timeout=45):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(studio, "_ssh", fake)
    with pytest.raises(RuntimeError) as err:
        studio._run_detached("gpu.example", 22, "python gen.py", "/root/jobs/abc",
                             timeout=60, poll=0)
    assert "启动生成任务超时" in str(err.value)


def test_never_finishing_raises_timeout_instead_of_hanging(monkeypatch):
    def fake(host, port, cmd, timeout=45):
        if "setsid nohup bash -c" in cmd:
            return 0, "launched", ""
        return 0, "RUNNING\n", ""  # 永远没写完退出码
    monkeypatch.setattr(studio, "_ssh", fake)

    with pytest.raises(RuntimeError) as err:
        studio._run_detached("gpu.example", 22, "python gen.py", "/root/jobs/abc",
                             timeout=0.05, poll=0)
    assert "生成超时" in str(err.value)


def test_cancel_flag_is_honoured_without_touching_the_remote(monkeypatch):
    fake = FakeSSH(codes=["RUNNING"] * 100)
    monkeypatch.setattr(studio, "_ssh", fake)
    job = {"id": "abc", "cancel": True}

    rc, _ = studio._run_detached("gpu.example", 22, "python gen.py",
                                 "/root/jobs/abc", timeout=60, job=job, poll=0)

    assert rc == 130                      # run_item 见到 130 会抛 InterruptedError
    assert fake.polls == 0                # 已取消就不必再问远端


def test_launch_timeout_recovers_when_job_actually_started(monkeypatch):
    """隧道刚断过时主连接是僵尸，launch 会卡超时；但任务可能已经起来了。

    这时候必须去确认，而不是直接判失败，更不能盲目再启一次（会两个 GPU 任务抢显存）。
    """
    resets = []

    def fake_ssh(host, port, cmd, timeout=45):
        if "pgrep -f" in cmd:
            return 0, "YES\n", ""
        if "setsid nohup bash -c" in cmd:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return 0, "0\n", ""   # 任务其实已经跑完，轮询立刻拿到 0

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "_ssh_reset_master",
                        lambda h, p: resets.append((h, p)))

    rc, _ = studio._run_detached("gpu.example", 22, "python gen.py",
                                 "/root/jobs/abc", timeout=60, poll=0)
    assert resets, "必须先丢掉僵尸主连接"


def test_launch_timeout_unknown_link_raises(monkeypatch):
    """连『任务是否在跑』都问不到时不能重试启动，只能报错。"""
    def fake_ssh(host, port, cmd, timeout=45):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "_ssh_reset_master", lambda h, p: None)
    monkeypatch.setattr(studio, "_remote_gen_alive", lambda h, p, t: None)

    with pytest.raises(RuntimeError) as err:
        studio._run_detached("gpu.example", 22, "python gen.py", "/root/jobs/abc",
                             timeout=60, poll=0)
    assert "启动生成任务超时" in str(err.value)


def test_stale_master_is_dropped_on_poll_failure(monkeypatch):
    """轮询碰到连接层错误时要丢掉主连接，否则后面每次都等满超时。"""
    resets = []
    polls = {"n": 0}

    def fake_ssh(host, port, cmd, timeout=45):
        if "setsid nohup bash -c" in cmd:
            return 0, "launched", ""
        if "tail -c" in cmd:
            return 0, "ok", ""
        polls["n"] += 1
        if polls["n"] == 1:
            return 255, "", "Connection closed by remote host"
        return 0, "0\n", ""

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "_ssh_reset_master", lambda h, p: resets.append(1))

    rc, _ = studio._run_detached("gpu.example", 22, "python gen.py",
                                 "/root/jobs/abc", timeout=60, poll=0)
    assert rc == 0
    assert resets, "rc=255 之后必须重置主连接"


def test_backend_stderr_goes_to_log_not_pollution(monkeypatch):
    """生成脚本的 stderr 现在写进 gen.log，失败时要能把尾部取回来。"""
    fake = FakeSSH(codes=[1], log="Traceback: CUDA out of memory")
    monkeypatch.setattr(studio, "_ssh", fake)

    rc, log = studio._run_detached("gpu.example", 22, "python gen.py",
                                    "/root/jobs/abc", timeout=60, poll=0)

    assert rc == 1
    assert "CUDA out of memory" in log
