"""ComfyUI 冷启动：模型恢复中不能用 180 秒的期限判死。

历史 14 个失败任务（25%）报的都是「ComfyUI 未就绪：已等待 180 秒」，
而真实原因是首次开机要把 30GB 模型从持久盘 rsync 到数据盘（/root/restore_fs.log 有记录）。
"""
import pytest

import app as studio


class FakeSSH:
    def __init__(self, rc, out="", err=""):
        self.rc, self.out, self.err = rc, out, err
        self.commands = []
        self.timeouts = []

    def __call__(self, host, port, cmd, timeout=45):
        self.commands.append(cmd)
        self.timeouts.append(timeout)
        return self.rc, self.out, self.err


def test_restoring_models_gets_a_longer_deadline(monkeypatch):
    fake = FakeSSH(rc=4)
    monkeypatch.setattr(studio, "_ssh", fake)
    monkeypatch.setattr(studio, "COMFY_RESTORE_WAIT", 900)

    with pytest.raises(RuntimeError) as err:
        studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False)

    joined = "\n".join(fake.commands)
    # 必须检测「持久盘有 .READY 但数据盘没有」= 正在恢复模型
    assert studio.AUTODL_MODEL_FS_READY in joined
    assert studio.AUTODL_MODEL_DST_READY in joined
    assert "restoring=1" in joined
    assert "900" in joined                     # 放宽后的期限进了脚本
    # ssh 本身的超时也得覆盖放宽后的等待，否则连接会先断
    assert fake.timeouts[0] >= 900
    # 报错要说清是在恢复模型，而不是笼统说没就绪
    assert "恢复模型" in str(err.value)
    assert "restore_fs.log" in str(err.value)


def test_plain_not_ready_still_reports_comfy_message(monkeypatch):
    fake = FakeSSH(rc=1)
    monkeypatch.setattr(studio, "_ssh", fake)

    with pytest.raises(RuntimeError) as err:
        studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False)
    assert "ComfyUI 未就绪" in str(err.value)
    assert "恢复模型" not in str(err.value)


def test_success_parses_three_fields(monkeypatch):
    fake = FakeSSH(rc=0, out="8188 current 0\n")
    monkeypatch.setattr(studio, "_ssh", fake)

    url = studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False)
    assert "8188" in url


def test_success_after_restore_also_parses(monkeypatch):
    """恢复过模型、最后成功了：restoring=1 也要能正常解析，不能当失败。"""
    fake = FakeSSH(rc=0, out="8188 current 1\n")
    monkeypatch.setattr(studio, "_ssh", fake)

    url = studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False)
    assert "8188" in url


def test_default_wait_uses_constant(monkeypatch):
    fake = FakeSSH(rc=1)
    monkeypatch.setattr(studio, "_ssh", fake)
    monkeypatch.setattr(studio, "COMFY_WAIT", 240)

    with pytest.raises(RuntimeError) as err:
        studio.prepare_generation_backend("gpu.example", 22, autodl=True, three_images=False)
    assert "240" in str(err.value)
