"""TDD Suite for Multi-Wi-Fi Auto-Roaming, Remote Share API & ESP32 Wi-Fi Mode Control."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.core import config
from app.db import database
from tools import master_manager_core as core


def _patch_open_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "")
    monkeypatch.setenv("PA_API_KEY", "")
    monkeypatch.setenv("DISPATCH_ONLY", "false")


def test_ssh_configure_wifi_always_on_uses_per_ssid_profile_without_deleting_others(monkeypatch) -> None:
    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)
    captured: list[str] = []

    def _fake_exec(_client, cmd: str, timeout: float = 45.0):
        captured.append(cmd)
        return (0, "WIFI_ALWAYS_ON_OK", "")

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec)
    res = core.ssh_configure_wifi_always_on(
        host="192.168.1.142",
        username="root",
        password="0000",
        ssid="HOME_WIFI_2.4GHz",
        wifi_password="supersecretpassword",
        priority=100,
    )
    assert res["ok"] is True
    assert res["con_name"] == "ptc-wifi-home-wifi-2-4ghz"
    assert "ptc-wifi-home-wifi-2-4ghz" in captured[0]
    # Must NOT delete generic ptc-wifi-always-on or unrelated SSIDs like SITE_WIFI
    assert "nmcli con delete ptc-wifi-always-on" not in captured[0]


def test_ssh_list_and_delete_saved_wifi_parse_nmcli_and_block_protected_board(monkeypatch) -> None:
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_list_saved_wifi("192.168.100.254", "root", "0000")
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_delete_saved_wifi("192.168.100.254", "root", "0000", "SITE_WIFI")

    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)
    monkeypatch.setattr(
        core,
        "_ssh_exec",
        lambda _c, _cmd, timeout=20.0: (
            0,
            "ACTIVE_SSID=HOME_WIFI_2.4GHz\n"
            "CON=HOME_WIFI_2.4GHz:802-11-wireless:yes:100:wlan0\n"
            "CON=SITE_WIFI:802-11-wireless:yes:90:--\n"
            "CON=tailscale0:tun:no:0:tailscale0\n",
            "",
        ),
    )
    listed = core.ssh_list_saved_wifi("192.168.1.142", "root", "0000")
    assert listed["ok"] is True
    assert listed["active_ssid"] == "HOME_WIFI_2.4GHz"
    names = [p["name"] for p in listed["profiles"]]
    assert names == ["HOME_WIFI_2.4GHz", "SITE_WIFI"]
    assert listed["profiles"][0]["active"] is True
    assert listed["profiles"][1]["priority"] == 90

    monkeypatch.setattr(core, "_ssh_exec", lambda _c, _cmd, timeout=20.0: (0, "WIFI_DELETED", ""))
    deleted = core.ssh_delete_saved_wifi("192.168.1.142", "root", "0000", "Office 2.4G")
    assert deleted["ok"] is True


def test_api_network_remote_share_returns_active_wifi_lan_and_tailscale_without_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "share.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    fake_snapshot = {
        "active_ssid": "HOME_WIFI_2.4GHz",
        "lan_ip": "192.168.1.142",
        "lan_url": "http://192.168.1.142:8000",
        "saved_wifis": [
            {"name": "HOME_WIFI_2.4GHz", "priority": 100, "active": True},
            {"name": "SITE_WIFI", "priority": 90, "active": False},
        ],
        "tailscale_online": True,
        "tailscale_dns": "ptc-master-2.example.ts.net",
        "funnel_active": True,
        "funnel_url": "https://ptc-master-2.example.ts.net",
        "share_url": "https://ptc-master-2.example.ts.net",
    }

    with TestClient(api_main.app) as client:
        with patch.object(api_main, "_collect_network_remote_share_snapshot", return_value=fake_snapshot):
            r = client.get("/api/network/remote-share")
            assert r.status_code == 200
            body = r.json()
            assert body["active_ssid"] == "HOME_WIFI_2.4GHz"
            assert body["lan_url"] == "http://192.168.1.142:8000"
            assert body["funnel_active"] is True
            assert body["share_url"] == "https://ptc-master-2.example.ts.net"
            raw_txt = str(body).lower()
            assert "password" not in raw_txt and "wifi_pass" not in raw_txt and "node_token" not in raw_txt


def test_api_node_wifi_mode_dispatches_and_blocks_protected_ip_in_wifi_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "wifi_mode.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    dispatched: list[dict] = []

    class _FakeHub:
        def is_online(self, nid: str) -> bool:
            return nid == "esp32-zone-1"

        def get_metadata(self, nid: str):
            return {"app_version": "esp32c3-3.2.0"}

        async def dispatch_command(self, payload: dict, target_node_ids=None):
            dispatched.append(payload)
            return {nid: True for nid in (target_node_ids or [])}

    with TestClient(api_main.app) as client:
        with patch.object(api_main, "get_node_hub", return_value=_FakeHub()):
            # 1. Protected IP inside wifi_profiles MUST be rejected 403
            r_bad = client.post(
                "/api/nodes/esp32-zone-1/wifi-mode",
                json={
                    "wifi_mode": "manual",
                    "preferred_ssid": "SITE_WIFI",
                    "wifi_profiles": [
                        {"ssid": "SITE_WIFI", "master_host": "192.168.100.254", "master_port": 8000}
                    ],
                },
            )
            assert r_bad.status_code == 403

            # 2. Valid manual switch dispatches set_wifi_mode cleanly
            r_ok = client.post(
                "/api/nodes/esp32-zone-1/wifi-mode",
                json={
                    "wifi_mode": "manual",
                    "preferred_ssid": "SITE_WIFI",
                    "wifi_profiles": [
                        {"ssid": "HOME_WIFI_2.4GHz", "master_host": "192.168.1.142:8000", "master_port": 8000},
                        {"ssid": "SITE_WIFI", "master_host": "http://192.168.102.98:8000", "master_port": 8000},
                    ],
                },
            )
            assert r_ok.status_code == 200
            assert dispatched and dispatched[-1]["cmd"] == "set_wifi_mode"
            assert dispatched[-1]["wifi_mode"] == "manual"
            assert dispatched[-1]["preferred_ssid"] == "SITE_WIFI"
            assert dispatched[-1]["wifi_profiles"][0]["master_host"] == "192.168.1.142"
            assert dispatched[-1]["wifi_profiles"][1]["master_host"] == "192.168.102.98"

            # 3. Also /api/nodes/{node_id}/config must block 192.168.100.254 inside wifi_profiles
            r_cfg_bad = client.post(
                "/api/nodes/esp32-zone-1/config",
                json={"wifi_profiles": [{"ssid": "SITE_WIFI", "master_host": "192.168.100.254"}]},
            )
            assert r_cfg_bad.status_code == 403


def test_normalize_wifi_profiles_caps_strips_port_blocks_protected_ip_and_short_pass() -> None:
    # 1. Protected IP blocked
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.normalize_wifi_profiles(
            [{"ssid": "SITE_WIFI", "pass": "12345678", "master_host": "http://192.168.100.254:8000"}]
        )
    # 2. Short WPA2 password (<8) blocked
    with pytest.raises(ValueError, match="8"):
        core.normalize_wifi_profiles(
            [{"ssid": "SITE_WIFI", "pass": "123456", "master_host": "192.168.102.98"}]
        )
    # 3. Normalizes up to 4 slots and strips scheme/path/:port
    cleaned = core.normalize_wifi_profiles(
        [
            {"ssid": "HOME_WIFI_2.4GHz", "pass": "lalitpass1", "master_host": "http://192.168.1.142:8000/"},
            {"ssid": "SITE_WIFI", "pass": "ptciotpass", "master_host": "192.168.102.98:8000"},
            {"ssid": "Backup1", "pass": "backuppass1", "master_host": "192.168.10.2"},
            {"ssid": "Backup2", "pass": "backuppass2", "master_host": "192.168.10.3"},
            {"ssid": "Overflow5", "pass": "overflow55", "master_host": "192.168.10.4"},
        ]
    )
    assert len(cleaned) == 4
    assert cleaned[0]["master_host"] == "192.168.1.142"
    assert cleaned[1]["master_host"] == "192.168.102.98"


def test_build_esp32_provision_payload_and_set_wifi_mode_usb(monkeypatch) -> None:
    payload = core.build_esp32_provision_payload(
        node_id="esp32-zone-3",
        node_name="โซน 3",
        oled_label="PTC",
        wifi_ssid="HOME_WIFI_2.4GHz",
        wifi_pass="lalitpass1",
        master_host="http://192.168.1.142:8000",
        wifi_mode="manual",
        preferred_ssid="SITE_WIFI",
        wifi_profiles=[
            {"ssid": "HOME_WIFI_2.4GHz", "pass": "lalitpass1", "master_host": "192.168.1.142"},
            {"ssid": "SITE_WIFI", "pass": "ptciotpass", "master_host": "192.168.102.98"},
        ],
    )
    assert payload["master_host"] == "192.168.1.142"
    assert payload["wifi_mode"] == "manual"
    assert payload["preferred_ssid"] == "SITE_WIFI"
    assert len(payload["wifi_profiles"]) == 2

    sent: list[dict] = []
    monkeypatch.setattr(core, "_send_esp32_serial_provision", lambda port, p, wait_sec=0.1: (sent.append(p) or True, '{"ok":true}'))
    res = core.esp32_set_wifi_mode_usb(
        com_port="COM11",
        wifi_mode="manual",
        preferred_ssid="SITE_WIFI",
        wifi_profiles=[{"ssid": "SITE_WIFI", "pass": "ptciotpass", "master_host": "192.168.102.98:8000"}],
    )
    assert res["ok"] is True
    assert sent[-1]["cmd"] == "set_wifi_mode"
    assert sent[-1]["wifi_mode"] == "manual"
    assert sent[-1]["preferred_ssid"] == "SITE_WIFI"
    assert sent[-1]["wifi_profiles"][0]["master_host"] == "192.168.102.98"


def test_remote_share_snapshot_runs_without_mocking_the_collector(monkeypatch):
    """The real collector must run end to end (it once crashed with NameError: os)."""
    import subprocess

    from app.api import main as api_main

    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="")
    )
    snapshot = api_main._collect_network_remote_share_snapshot()
    assert isinstance(snapshot, dict) and snapshot
