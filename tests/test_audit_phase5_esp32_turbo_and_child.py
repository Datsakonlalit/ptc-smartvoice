"""Phase 5 TDD tests: ESP32-C3 Turbo Flash/Provision/OTA, Orange Pi Child Protocol & Desktop Tools."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sys
import types
from unittest.mock import MagicMock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.services.child_agent import ChildEdgeAgent
from app.services.child_agent_lite import ChildAgentLite
from tools import master_manager, master_manager_core as core


def test_esp32_firmware_has_authenticated_http_ota_and_per_board_softap_pass() -> None:
    main_cpp = (ROOT_DIR / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp").read_text(encoding="utf-8")
    assert "#include <Update.h>" in main_cpp
    assert "POST /api/ota" in main_cpp
    assert "Update.begin(" in main_cpp and "Update.end(true)" in main_cpp
    assert 'WiFi.softAP(apName.c_str(), "12345678")' not in main_cpp, "Hardcoded 12345678 SoftAP password must be removed"


def test_esp32_firmware_hash_is_deterministic_and_cache_hit_skips_compile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Source hash must be deterministic across calls
    h1 = core.compute_esp32_firmware_hash(ROOT_DIR)
    h2 = core.compute_esp32_firmware_hash(ROOT_DIR)
    assert len(h1) == 64 and h1 == h2

    # 2. Prepare fake prebuilt binary cache -> esp32_flash_usb must skip arduino-cli compile and invoke esptool directly!
    bin_cache_root = tmp_path / "bin_cache"
    entry_dir = bin_cache_root / h1
    entry_dir.mkdir(parents=True)
    (entry_dir / "app.bin").write_bytes(b"\xE9" + b"\x00" * 4096)
    (entry_dir / "bootloader.bin").write_bytes(b"\xE9" + b"\x00" * 1024)
    (entry_dir / "partitions.bin").write_bytes(b"\xAA\x50" + b"\x00" * 512)
    (entry_dir / "manifest.json").write_text(
        json.dumps({"hash": h1, "fw_version": "3.2.0", "app_offset": "0x10000"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(core, "_get_esp32_bin_cache_root", lambda: bin_cache_root)
    monkeypatch.setattr(core, "_find_esptool", lambda: Path("C:/fake/esptool.exe"))
    monkeypatch.setattr(core, "_find_arduino_cli", lambda: Path("C:/fake/arduino-cli.exe"))

    popen_cmds: list[list[str]] = []

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            popen_cmds.append(list(cmd))
            self.stdout = iter(["Writing at 0x00010000... (100 %)\n", "Hash of data verified.\n", "Hard resetting via RTS pin...\n"])
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    monkeypatch.setattr(core.subprocess, "Popen", _FakePopen)
    prov_calls: list[tuple] = []
    monkeypatch.setattr(
        core,
        "_send_esp32_serial_provision",
        lambda port, payload, wait_sec=1.2: (prov_calls.append((port, payload)), (True, '{"ok":true}'))[1],
    )

    res = core.esp32_flash_usb(
        repo_root=ROOT_DIR,
        com_port="COM10",
        wifi_ssid="SchoolWiFi",
        wifi_pass="secret",
        master_host="192.168.1.142",
        master_port=8000,
        node_id="esp32-zone-2",
        node_name="โซน 2",
        node_token="tok-abc",
    )
    assert res["ok"] is True
    assert res.get("cache_hit") is True
    assert len(popen_cmds) == 1
    assert "esptool" in popen_cmds[0][0].lower()
    assert "921600" in popen_cmds[0]
    assert len(prov_calls) == 1
    assert prov_calls[0][1]["node_id"] == "esp32-zone-2"


def test_esp32_provision_usb_and_ota_update_exist_and_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(
        core,
        "_send_esp32_serial_provision",
        lambda port, payload, wait_sec=0.1: (sent.append(payload), (True, '{"ok":true,"provisioned":true}'))[1],
    )
    res = core.esp32_provision_usb(
        com_port="COM10",
        node_id="esp32-zone-1",
        node_name="อาคาร 1",
        oled_label="B1",
        wifi_ssid="PTC_IoT",
        wifi_pass="pass",
        master_host="192.168.1.142",
        master_port=8000,
        node_token="tok-123",
    )
    assert res["ok"] is True
    assert sent[0]["cmd"] == "provision"
    assert sent[0]["node_id"] == "esp32-zone-1"

    # Test Wi-Fi OTA uploader
    bin_file = tmp_path / "app.bin"
    bin_file.write_bytes(b"\xE9" + b"\xAB" * 2048)
    ota_reqs: list[tuple] = []

    class _FakeResp:
        status = 200
        def read(self):
            return b'{"ok":true,"ota":true,"rebooting":true}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=30.0):
        ota_reqs.append((req.full_url, dict(req.header_items()), len(req.data or b"")))
        return _FakeResp()

    monkeypatch.setattr(core.urllib.request, "urlopen", fake_urlopen)
    ota_res = core.esp32_ota_update("192.168.1.55", bin_file, node_token="tok-123")
    assert ota_res["ok"] is True
    assert ota_reqs[0][0] == "http://192.168.1.55:8081/api/ota"
    assert ota_reqs[0][2] == 2049


def test_child_agents_request_sr0_send_fw_version_and_use_v3_states(tmp_path: Path) -> None:
    payload = b"RIFF" + b"\x00" * 40 + b"audio"
    sha = hashlib.sha256(payload).hexdigest()
    urls_seen: list[str] = []

    async def fake_dl_async(url: str, headers: dict[str, str]) -> bytes:
        urls_seen.append(url)
        return payload

    agent = ChildEdgeAgent(
        node_id="opi-zone-1",
        master_http_url="http://192.168.1.142:8000",
        node_token="tok",
        cache_dir=tmp_path / "full",
        relay=MagicMock(),
        audio_driver=MagicMock(),
        downloader=fake_dl_async,
    )
    asyncio.run(agent.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}"))
    assert "sr=0" in urls_seen[-1], f"ChildEdgeAgent must pass sr=0 to avoid Master Lite 22050Hz SHA-256 mismatch: {urls_seen[-1]}"
    reg = agent.build_register_payload()
    assert reg.get("fw_version") == "3.2.0"

    urls_lite: list[str] = []
    lite = ChildAgentLite(
        node_id="opi-lite-1",
        master_ws_url="ws://192.168.1.142:8000/ws/node/opi-lite-1",
        node_token="tok",
        cache_dir=str(tmp_path / "lite"),
        relay=MagicMock(),
        audio=MagicMock(),
        downloader=lambda url, hdrs: (urls_lite.append(url), payload)[1],
    )
    lite.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}")
    assert "sr=0" in urls_lite[-1]
    assert lite.build_register_payload().get("fw_version") == "3.2.0"


def test_tools_security_env_comments_shlex_restore_and_tauri_csp(tmp_path: Path) -> None:
    # 1. read_env_file skips # comments
    env_p = tmp_path / ".env"
    env_p.write_text("# COMMENT=bad\nPA_API_KEY=good123\n", encoding="utf-8")
    parsed = core.read_env_file(env_p)
    assert "# COMMENT" not in parsed
    assert parsed["PA_API_KEY"] == "good123"

    # 2. build_child_install_command prevents $(...) command injection via shlex.quote
    cmd = core.build_child_install_command(zone_name="$(whoami)", master_host="192.168.1.1", node_token="tok")
    assert '"$(whoami)"' not in cmd
    assert "'$(whoami)'" in cmd

    # 3. master_manager.py accepts path/backup_path/zip_path and checks Origin header
    mm_src = (ROOT_DIR / "tools" / "master_manager.py").read_text(encoding="utf-8")
    assert 'body.get("zip_path") or body.get("backup_path") or body.get("path")' in mm_src
    assert "Origin" in mm_src

    # 4. Tauri CSP is non-null & lib.rs registers esp32_provision_usb + esp32_ota_update
    tauri_cfg = json.loads((ROOT_DIR / "desktop-rust" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert tauri_cfg["app"]["security"]["csp"] is not None
    lib_rs = (ROOT_DIR / "desktop-rust" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "esp32_provision_usb" in lib_rs
    assert "esp32_ota_update" in lib_rs
