"""结果回传并行分片：把单连接限速拆成多条连接。

实测 AutoDL 国际上行单流约 76KB/s，8 路并行可到约 495KB/s。
但分片必须「失败即退回整文件单流」，绝不能因为分片出问题而丢结果。
"""

import os

import pytest

import app as studio


PAYLOAD = bytes(range(256)) * 1200  # 307200 字节，超过 SHARD_FETCH_MIN


def _fake_ssh_factory(split_ok=True, parts=4):
    """按命令内容返回不同结果：split 命令返回分片数，其余当清理命令。"""
    calls = []

    def fake_ssh(host, port, cmd, timeout=45):
        calls.append(cmd)
        if "split -n" in cmd:
            if not split_ok:
                return 1, "", "split: cannot open"
            return 0, f"{parts}\n", ""
        return 0, "", ""

    return fake_ssh, calls


def _fake_scp_factory(full=PAYLOAD, parts=4, corrupt_part=None):
    """模拟 _scp_down：分片名以 .pzNN 结尾，其余按整文件处理。"""
    calls = []
    chunk = (len(full) + parts - 1) // parts

    def fake_scp(host, port, src, dst, timeout=45, mux_suffix=""):
        calls.append((src, dst, mux_suffix))
        if ".pz" in src:
            idx = int(src[-2:])
            data = full[idx * chunk:(idx + 1) * chunk]
            if corrupt_part is not None and idx == corrupt_part:
                data = data[:-1]
        else:
            data = full
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as fh:
            fh.write(data)

    return fake_scp, calls


def test_small_file_uses_single_stream(monkeypatch, tmp_path):
    monkeypatch.setattr(studio, "SHARD_FETCH_MIN", 10 ** 9)
    scp, calls = _fake_scp_factory(full=b"tiny")
    monkeypatch.setattr(studio, "_remote_size", lambda *a: 4)
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", lambda *a, **k: (0, "0", ""))

    dst = tmp_path / "out" / "00.webp"
    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png", str(dst), shards=8)

    assert dst.read_bytes() == b"tiny"
    assert len(calls) == 1 and calls[0][0] == "/root/out/00.png"


def test_single_shard_falls_back_to_single_stream(monkeypatch, tmp_path):
    scp, calls = _fake_scp_factory()
    probed = []
    monkeypatch.setattr(studio, "_remote_size", lambda *a: probed.append(1) or len(PAYLOAD))
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", lambda *a, **k: (0, "0", ""))

    dst = tmp_path / "00.webp"
    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png", str(dst), shards=1)

    assert dst.read_bytes() == PAYLOAD
    assert len(calls) == 1 and calls[0][0] == "/root/out/00.png"
    assert probed == []  # 关闭状态不能多付一次远端探测


def test_default_shard_count_is_disabled():
    """2026-12-10 复测单流已不限于，分片反而更慢，默认必须关闭。"""
    assert studio.SHARD_FETCH == 1


def test_split_failure_falls_back_to_single_stream(monkeypatch, tmp_path):
    scp, calls = _fake_scp_factory()
    ssh, _ = _fake_ssh_factory(split_ok=False)
    monkeypatch.setattr(studio, "_remote_size", lambda *a: len(PAYLOAD))
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", ssh)

    dst = tmp_path / "00.webp"
    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png", str(dst), shards=8)

    assert dst.read_bytes() == PAYLOAD
    assert [c[0] for c in calls] == ["/root/out/00.png"]


def test_shards_are_fetched_in_parallel_on_separate_connections(monkeypatch, tmp_path):
    scp, calls = _fake_scp_factory()
    ssh, _ = _fake_ssh_factory(parts=4)
    monkeypatch.setattr(studio, "_remote_size", lambda *a: len(PAYLOAD))
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", ssh)

    dst = tmp_path / "00.webp"
    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png", str(dst), shards=4)

    assert dst.read_bytes() == PAYLOAD  # 顺序拼接后必须逐字节还原
    shard_calls = [c for c in calls if ".pz" in c[0]]
    assert len(shard_calls) == 4
    # 每片一条独立连接，否则并行流量会挤进同一条 TCP
    assert len({c[2] for c in shard_calls}) == 4
    assert all(c[2] for c in shard_calls)


def test_size_mismatch_discards_join_and_refetches(monkeypatch, tmp_path):
    scp, calls = _fake_scp_factory(corrupt_part=2)
    ssh, _ = _fake_ssh_factory(parts=4)
    monkeypatch.setattr(studio, "_remote_size", lambda *a: len(PAYLOAD))
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", ssh)

    dst = tmp_path / "00.webp"
    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png", str(dst), shards=4)

    assert dst.read_bytes() == PAYLOAD
    assert calls[-1][0] == "/root/out/00.png"  # 最后一次是整文件重取
    assert not list(tmp_path.glob(".shard-*"))  # 临时目录要清掉


def test_remote_parts_are_removed_after_transfer(monkeypatch, tmp_path):
    scp, _ = _fake_scp_factory()
    ssh, ssh_calls = _fake_ssh_factory(parts=4)
    monkeypatch.setattr(studio, "_remote_size", lambda *a: len(PAYLOAD))
    monkeypatch.setattr(studio, "_scp_down", scp)
    monkeypatch.setattr(studio, "_ssh", ssh)

    studio._fetch_sharded("gpu.example", 22, "/root/out/00.png",
                          str(tmp_path / "00.webp"), shards=4)

    assert any(c.startswith("rm -f") and ".pz" in c for c in ssh_calls)
