import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tools import master_manager_core as core

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKER_PATH = REPO_ROOT / "tools" / "pa_bridge_worker.py"


def test_all_mutating_ssh_functions_block_protected_board():
    """Defense-in-Depth Layer 3: all 7 mutating SSH functions must reject 192.168.100.254."""
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_set_child_static_ip("192.168.100.254", "root", "pw", "wlan0", "192.168.1.50/24", "192.168.1.1")
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_cleanup_child("192.168.100.254", "root", "pw")
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_auto_setup_child(REPO_ROOT, "192.168.100.254", "root", "pw", "Z1", "192.168.1.1", "tok")
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_diagnose_and_heal("192.168.100.254", "root", "pw", auto_heal=True)
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_install_tailscale("192.168.100.254", "root", "pw")
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_fast_sync_master("192.168.100.254", "root", "pw", REPO_ROOT)


def test_worker_blocks_protected_ip_inside_base_url():
    proc = subprocess.Popen(
        [sys.executable, str(WORKER_PATH)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
    )
    try:
        req1 = json.dumps({
            "id": "url1",
            "op": "control_node_relay",
            "params": {"base_url": "http://192.168.100.254:8000", "node_id": "z1", "state": True},
        }) + "\n"
        req2 = json.dumps({
            "id": "url2",
            "op": "esp32_update_config",
            "params": {"base_url": "http://192.168.100.254:8000", "node_id": "z1", "master_host": "192.168.1.142"},
        }) + "\n"
        out, err = proc.communicate(input=req1 + req2, timeout=10)
        assert proc.returncode == 0, err
        by_id = {e["id"]: e for e in (json.loads(l) for l in out.splitlines() if l.strip()) if e.get("type") == "result"}
        assert by_id["url1"]["ok"] is False and "192.168.100.254" in by_id["url1"]["error"]
        assert by_id["url2"]["ok"] is False and "192.168.100.254" in by_id["url2"]["error"]
    finally:
        if proc.poll() is None:
            proc.kill()


def test_pa_bridge_worker_exists_and_handles_ping_and_protected_ip():
    assert WORKER_PATH.is_file(), "tools/pa_bridge_worker.py must exist"

    # Spawn real worker subprocess over UTF-8 NDJSON stdio
    proc = subprocess.Popen(
        [sys.executable, str(WORKER_PATH)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
    )
    try:
        # 1. Ping operation
        req1 = json.dumps({"id": "j1", "op": "ping", "params": {}}, ensure_ascii=False) + "\n"
        # 2. Mutating op targeting protected IP must fail cleanly in NDJSON
        req2 = (
            json.dumps(
                {
                    "id": "j2",
                    "op": "ssh_reboot_board",
                    "params": {"host": "192.168.100.254", "username": "root", "password": "pw"},
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        # 3. Unknown op returns clean error
        req3 = json.dumps({"id": "j3", "op": "unknown_op", "params": {}}) + "\n"

        out, err = proc.communicate(input=req1 + req2 + req3, timeout=10)
        assert proc.returncode == 0, f"Worker failed: {err}"

        events = [json.loads(line) for line in out.splitlines() if line.strip()]
        by_id = {e["id"]: e for e in events if e.get("type") == "result"}

        assert by_id["j1"]["ok"] is True
        assert by_id["j1"]["data"]["pong"] is True

        assert by_id["j2"]["ok"] is False
        assert "192.168.100.254" in by_id["j2"]["error"]

        assert by_id["j3"]["ok"] is False
    finally:
        if proc.poll() is None:
            proc.kill()


def test_ssh_jobs_accept_a_pasted_web_address(monkeypatch):
    """'192.168.102.98:8000' in the IP box used to end in 'getaddrinfo failed'."""
    from tools import pa_bridge_worker as worker

    seen = []

    def inspect(host, **_kwargs):
        seen.append(host)
        return {"ok": True}

    monkeypatch.setattr(worker.core, "ssh_inspect_child_network", inspect)
    for typed in ("192.168.102.98:8000", "http://192.168.102.98:8000/", " 192.168.102.98 "):
        worker.handle_operation("t", "ssh_inspect", {"host": typed})
    assert seen == ["192.168.102.98"] * 3


def test_desktop_buttons_are_not_blocked_by_the_page_policy():
    """Tauri adds hashes to the policy, which switches 'unsafe-inline' off and kills every onclick button."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "desktop-rust"
    assert 'onclick="' in (root / "dist" / "index.html").read_text(encoding="utf-8")
    security = json.loads((root / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["app"]["security"]
    assert {"script-src", "style-src"} <= set(security["dangerousDisableAssetCspModification"])
