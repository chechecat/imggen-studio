import threading
import time

import app as studio


def test_lora_catalog_returns_before_ssh_inventory_and_shares_the_probe(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []
    installed = studio.LORA_PRESETS[0]["file"]

    def check_inventory(host, port, command, timeout):
        calls.append((host, port))
        started.set()
        assert release.wait(5)
        return 0, f"/root/ComfyUI/models/loras/{installed}\n", ""

    monkeypatch.setattr(studio, "_LORA_CACHE", {})
    monkeypatch.setattr(studio, "_LORA_PROBES", set())
    monkeypatch.setattr(studio, "autodl_config", lambda: {"host": "gpu.test", "port": 22})
    monkeypatch.setattr(studio, "_ssh", check_inventory)

    def catalog():
        with studio.app.test_request_context("/api/loras?platform=autodl"):
            return studio.api_loras().get_json()

    try:
        first = catalog()
        assert started.wait(1)
        second = catalog()
        assert first == second
        assert first["refresh_pending"] and not first["available_known"]
        assert all(option["available"] for option in first["loras"])
        assert calls == [("gpu.test", 22)]
    finally:
        release.set()

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        updated = catalog()
        if not updated["refresh_pending"]:
            break
        time.sleep(0.01)
    assert updated["available_known"] and not updated["refresh_pending"]
    assert {option["file"] for option in updated["loras"] if option["available"]} == {"none", installed}
