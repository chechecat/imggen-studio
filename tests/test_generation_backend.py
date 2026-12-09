from pathlib import Path
import subprocess

import pytest

import app as studio


@pytest.mark.parametrize(("reply", "expected"), [
    ("8188 current", []),
    ("8188 missing", ["/root/pose-skill/"]),
    ("18188 old", ["run_pose_transfer.py", "run_wan_i2v.py", "qwen_pose_test.py"]),
    ("8188 three", ["run_pose_transfer.py", "qwen_pose_test.py"]),
])
def test_backend_prepare_checks_ready_gpu_and_scripts_in_one_session(monkeypatch, reply, expected):
    commands = []
    uploads = []

    def ssh(host, port, command, timeout):
        commands.append(command)
        return 0, f"backend banner\n{reply}\n", ""

    def sync(host, port, source, destination):
        assert source == destination
        uploads.append(source)

    monkeypatch.setattr(studio, "_ssh", ssh)
    monkeypatch.setattr(studio, "_rsync_up", sync)
    url = studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=True)
    assert url == "http://127.0.0.1:" + reply.split()[0]
    assert len(commands) == 1 and str(studio.AUTODL_START) in commands[0] and "--outfit-ref" in commands[0]
    assert [s if s.endswith("/") else s.rsplit("/", 1)[-1] for s in uploads] == expected


def test_backend_prepare_retries_a_transient_ssh_timeout(monkeypatch):
    attempts = iter([(255, "", "Connection timed out during banner exchange"), (0, "8188 current", "")])
    monkeypatch.setattr(studio, "_ssh", lambda *args, **kwargs: next(attempts))

    assert studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False) == "http://127.0.0.1:8188"


def test_failed_scp_does_not_publish_a_partial_image(monkeypatch, tmp_path):
    def download(command, **kwargs):
        Path(command[-1]).write_bytes(b"partial image")
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(studio.subprocess, "run", download)
    dest = tmp_path / "00.png"
    with pytest.raises(subprocess.TimeoutExpired):
        studio._scp_down("gpu.example", 22, "/tmp/00.png", str(dest))
    assert not list(tmp_path.iterdir())
