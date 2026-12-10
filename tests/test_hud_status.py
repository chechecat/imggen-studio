"""右上角四个东西的守门测试。

背景（2026-12-10 用户要求）：把账号/积分按钮从侧边栏底部挪到右上角，
并在旁边加遮罩开关、获取会员、GPU 状态灯。

前端没有 JS 测试框架，所以这里守两头：
1. 结构：`static/index.html` 里状态条在 `<main>` 的第一个孩子，四个控件都在，
   账号卡不再留在侧边栏（否则会同时出现两份）；
2. 后端：`/api/gpu/status` 的灯色映射、15 秒缓存、不泄露 host/port。

灯色含义（页面上按 `data-gpu` 上色）：
  ready = 绿（SSH 通 + ComfyUI 200）、ssh = 黄（SSH 通但 ComfyUI 没起）、
  down = 红（SSH 不通）、checking = 灰（第一次检测还没回来）。
"""
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.fixture
def studio():
    import app as studio_app
    studio_app.app.config["TESTING"] = True
    return studio_app


@pytest.fixture
def client(studio):
    """所有 /api/* 都需要登录（app.py 的 _require_login），这里造一个临时账号 + 会话。

    端点是给已登录用户的右上角状态灯用的，未登录就不该能触发 SSH 探测。
    """
    import uuid
    store = studio.USER_STORE
    email = f"probe-hud-{uuid.uuid4().hex[:8]}@example.invalid"
    user = store.create_user(email, "Field-Note-7q4v", "H", status="active")
    token, _ = store.create_session(user["id"], "127.0.0.1", "probe-hud")
    c = studio.app.test_client()
    c.set_cookie("imggen_session", token)
    try:
        yield c
    finally:
        store.delete_session(token)
        store.delete_user(user["id"])


def html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def css() -> str:
    return (STATIC / "app.css").read_text(encoding="utf-8")


# ---------- 1) 结构：在右上角，不在侧边栏 ----------

def test_hud_is_the_first_thing_in_main():
    body = html()
    main_at = body.index("<main>")
    hud_at = body.index('id="studio-hud"')
    workbench_at = body.index('id="view-workbench"')
    assert main_at < hud_at < workbench_at, "状态条要在 main 顶部、比任何视图都靠前"


def test_hud_is_not_inside_the_sidebar():
    body = html()
    nav_end = body.index("</nav>")
    assert body.index('id="studio-hud"') > nav_end, "状态条不能在侧边栏里"


def test_account_card_left_the_sidebar():
    """账号卡只能有一份：搬到右上角后，侧边栏里那份必须删掉。"""
    body = html()
    assert body.count('id="account-box"') == 1
    nav_end = body.index("</nav>")
    assert body.index('id="account-box"') > nav_end


def test_hud_has_all_four_controls():
    body = html()
    for needle in ('id="hud-gpu"', 'id="hud-mask"', 'id="hud-member"',
                   'id="account-box"', 'id="account-credits"'):
        assert needle in body, needle


def test_hud_sits_in_normal_flow_not_fixed():
    """fixed 会盖住右侧的「最近生成」缩略图。"""
    rule = re.search(r"\.studio-hud\{([^}]*)\}", css())
    assert rule, "找不到 .studio-hud 样式"
    decl = rule.group(1)
    assert "position:fixed" not in decl.replace(" ", "")
    assert "justify-content:flex-end" in decl.replace(" ", ""), "要靠右排"


def test_gpu_light_has_all_four_colours():
    sheet = css()
    for state in ("ready", "ssh", "down", "checking"):
        assert '.studio-hud[data-gpu="%s"] .hud-dot' % state in sheet, state


# ---------- 2) 遮罩开关只有一份状态 ----------

def test_mask_button_and_settings_switch_share_one_handler():
    source = js()
    assert "function toggleNsfw()" in source
    assert "$('#hud-mask').addEventListener('click', toggleNsfw)" in source
    assert "$('#pref-nsfw').addEventListener('click'" in source
    # 设置页那次点击必须也走 toggleNsfw，不能自己再写一遍赋值
    seg = source[source.index("$('#pref-nsfw').addEventListener('click'"):]
    seg = seg[:seg.index("});")]
    assert "toggleNsfw()" in seg, "设置页开关必须复用同一个函数"


def test_apply_nsfw_updates_the_hud_button():
    source = js()
    seg = source[source.index("function applyNsfw()"):]
    seg = seg[:seg.index("\n}\n")]
    assert "hud-mask" in seg
    assert "aria-pressed" in seg, "按钮的按下态要跟着状态走"


# ---------- 3) 会员按钮 ----------

def test_member_button_hidden_for_members_and_guests():
    source = js()
    seg = source[source.index("function renderHudMember()"):]
    seg = seg[:seg.index("\n}\n")]
    assert "btn.hidden = !loggedIn || member" in seg
    assert "member_request" in seg, "已提交申请要能显示成「审核中」"


def test_member_button_leads_to_the_application_banner():
    source = js()
    assert "function focusMemberBanner()" in source
    seg = source[source.index("$('#hud-member').addEventListener"):]
    seg = seg[:seg.index("});")]
    assert "showView('settings')" in seg
    # 设置页异步加载，得缓一拍再滚；直接同步调会扑空
    assert "setTimeout(focusMemberBanner" in seg


# ---------- 4) GPU 灯：后端 ----------

def _probe(studio, monkeypatch, rc, out, err="", exc=None):
    def fake_ssh(host, port, cmd, timeout=20):
        if exc:
            raise exc
        return rc, out, err

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h.example", "port": 22})
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "at", 0.0)
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "payload", None)


def test_ready_when_ssh_and_comfy_are_up(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 0, "200\n")
    body = client.get("/api/gpu/status").get_json()
    assert body["state"] == "ready"
    assert body["ssh"] is True and body["comfy"] is True
    assert body["label"]


def test_ssh_but_no_comfy_is_a_warning_not_a_failure(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 0, "000\n")
    body = client.get("/api/gpu/status").get_json()
    assert body["state"] == "ssh"
    assert body["comfy"] is False


def test_ssh_failure_is_down(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 255, "", "ssh: connect to host h.example port 22: Connection refused")
    body = client.get("/api/gpu/status").get_json()
    assert body["state"] == "down"
    assert body["ssh"] is False


def test_ssh_exception_does_not_500(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 0, "", exc=TimeoutError("timed out"))
    r = client.get("/api/gpu/status")
    assert r.status_code == 200, "检测失败也要给灯一个颜色，不能把页面打成 500"
    assert r.get_json()["state"] == "down"


def test_status_is_cached_so_polling_does_not_hammer_the_gpu_host(studio, client, monkeypatch):
    calls = {"n": 0}

    def fake_ssh(host, port, cmd, timeout=20):
        calls["n"] += 1
        return 0, "200\n", ""

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h.example", "port": 22})
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "at", 0.0)
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "payload", None)

    first = client.get("/api/gpu/status").get_json()
    second = client.get("/api/gpu/status").get_json()
    third = client.get("/api/gpu/status").get_json()
    assert calls["n"] == 1, "15 秒内只该真查一次，实际 %d 次" % calls["n"]
    assert first["cached"] is False
    assert second["cached"] is True and third["cached"] is True
    assert second["state"] == first["state"]


def test_force_bypasses_the_cache(studio, client, monkeypatch):
    calls = {"n": 0}

    def fake_ssh(host, port, cmd, timeout=20):
        calls["n"] += 1
        return 0, "200\n", ""

    monkeypatch.setattr(studio, "_ssh", fake_ssh)
    monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "h.example", "port": 22})
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "at", 0.0)
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "payload", None)

    client.get("/api/gpu/status")
    body = client.get("/api/gpu/status?force=1").get_json()
    assert calls["n"] == 2, "点一下重测应该真的再查一次"
    assert body["cached"] is False


def test_status_never_leaks_host_or_port(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 0, "200\n")
    raw = client.get("/api/gpu/status").get_data(as_text=True)
    assert "h.example" not in raw, "状态灯不需要知道后端地址"
    body = client.get("/api/gpu/status").get_json()
    assert "host" not in body and "port" not in body


def test_concurrent_poll_returns_last_known_instead_of_blocking(studio, client, monkeypatch):
    """另一个线程正在查时，新请求拿到旧值（或「检测中」），绝不排队等 20 秒。"""
    _probe(studio, monkeypatch, 0, "200\n")
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "payload",
                        {"state": "ready", "label": "GPU 就绪", "ssh": True, "comfy": True,
                         "detail": "old"})
    monkeypatch.setitem(studio._GPU_STATUS_CACHE, "at", 0.0)
    assert studio._GPU_STATUS_LOCK.acquire(blocking=False)
    try:
        body = client.get("/api/gpu/status").get_json()
    finally:
        studio._GPU_STATUS_LOCK.release()
    assert body["state"] == "ready", "抢不到锁时应回上一次的灯色"
    assert body["cached"] is True


def test_first_poll_without_lock_says_checking(studio, client, monkeypatch):
    _probe(studio, monkeypatch, 0, "200\n")
    assert studio._GPU_STATUS_LOCK.acquire(blocking=False)
    try:
        body = client.get("/api/gpu/status").get_json()
    finally:
        studio._GPU_STATUS_LOCK.release()
    assert body["state"] == "checking", "还没有任何结果时不能谎报在线或离线"


def test_anonymous_cannot_probe_the_backend(studio, monkeypatch):
    """未登录不能通过这个接口触发 SSH（也就不会把后端地址暴露出去）。"""
    _probe(studio, monkeypatch, 0, "200\n")
    r = studio.app.test_client().get("/api/gpu/status")
    assert r.status_code == 401
