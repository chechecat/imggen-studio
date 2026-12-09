"""SSH 连接复用（ControlMaster）参数必须正确挂到每一次 ssh/scp/rsync 调用上。

跨境 RackNerd→AutoDL 单次握手 3.7–4.6 秒，一个任务要建 3 次以上连接；
复用的目的就是把这几秒合并成一次。复用失效必须是「安全降级」，不能导致任务失败。
"""
from pathlib import Path

import pytest

import app as studio


def _record_run(monkeypatch, returncode=0, stdout="ok", stderr=""):
    calls = []

    class Result:
        def __init__(self):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(command, **kwargs):
        calls.append(list(command))
        return Result()

    monkeypatch.setattr(studio.subprocess, "run", fake_run)
    return calls


def test_ssh_and_scp_carry_control_master_options(monkeypatch, tmp_path):
    monkeypatch.setattr(studio, "SSH_MUX", True)
    monkeypatch.setattr(studio, "SSH_MUX_DIR", tmp_path / "mux")
    calls = _record_run(monkeypatch)

    studio._ssh("gpu.example", 22, "echo ok")
    studio._scp_up("gpu.example", 22, "/tmp/a.png", "/root/in/a.png")
    studio._scp_down("gpu.example", 22, "/root/out/00.png", str(tmp_path / "00.png"))

    assert len(calls) == 3
    for command in calls:
        joined = " ".join(command)
        assert "ControlMaster=auto" in joined
        assert f"ControlPath={tmp_path / 'mux'}/%C" in joined
        assert "ControlPersist=" in joined


def test_mux_can_be_disabled_by_env_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(studio, "SSH_MUX", False)
    monkeypatch.setattr(studio, "SSH_MUX_DIR", tmp_path / "mux")
    calls = _record_run(monkeypatch)

    studio._ssh("gpu.example", 22, "echo ok")

    assert "ControlMaster=auto" not in " ".join(calls[0])


def test_mux_degrades_silently_when_dir_is_not_writable(monkeypatch, tmp_path):
    """控制目录不可写时必须退回普通连接，而不是让任务失败。"""
    monkeypatch.setattr(studio, "SSH_MUX", True)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory")  # mkdir 会抛 NotADirectoryError(OSError)
    monkeypatch.setattr(studio, "SSH_MUX_DIR", blocked)

    assert studio._ssh_mux_opts() == []

    calls = _record_run(monkeypatch)
    rc, out, _ = studio._ssh("gpu.example", 22, "echo ok")
    assert rc == 0
    assert "ControlMaster=auto" not in " ".join(calls[0])


def test_rsync_also_reuses_the_connection(monkeypatch, tmp_path):
    monkeypatch.setattr(studio, "SSH_MUX", True)
    monkeypatch.setattr(studio, "SSH_MUX_DIR", tmp_path / "mux")
    calls = _record_run(monkeypatch)

    studio._rsync_up("gpu.example", 22, "/tmp/x", "/root/x")

    joined = " ".join(calls[0])
    assert "ControlMaster=auto" in joined
    # rsync 通过 -e 传 ssh 参数，必须成对出现
    assert joined.count("ControlMaster=auto") == 1


def test_close_masters_removes_sockets(monkeypatch, tmp_path):
    mux = tmp_path / "mux"
    mux.mkdir()
    (mux / "abc123").write_text("")
    monkeypatch.setattr(studio, "SSH_MUX_DIR", mux)

    _record_run(monkeypatch)
    studio._ssh_close_masters()

    assert list(mux.iterdir()) == []
