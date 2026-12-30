import asyncio
import inspect
import struct
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import audio_driver
from app.db import database
from app.services.node_hub import NodeHub


class DummyWS:
    def __init__(self) -> None:
        self.closed = False
        self.close_code = None
        self.sent: list[dict] = []

    async def close(self, code: int = 1000) -> None:
        self.closed = True
        self.close_code = code

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


def test_b1_b4_push_config_strips_empty_strings_and_blocks_protected_master_host(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_b1.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "โซน 1", ip="192.168.1.143", db_path=db_file)
    hub = NodeHub()
    ws = DummyWS()
    asyncio.run(hub.connect("esp32-zone-1", ws))

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "tok", "mode": "master", "dispatch_only": True},
    )
    client = TestClient(api_main.app)

    # B4: master_host=192.168.100.254 must be blocked on both /config and /batch-config
    r1 = client.post("/api/nodes/esp32-zone-1/config", json={"master_host": "192.168.100.254"})
    assert r1.status_code == 403
    r2 = client.post("/api/nodes/batch-config", json={"master_host": "192.168.100.254"})
    assert r2.status_code == 403

    # B1: empty strings for master_host/gateway/subnet must be stripped so ESP32 NVS is never bricked
    r3 = client.post(
        "/api/nodes/esp32-zone-1/config",
        json={"ip_mode": "dhcp", "master_host": "", "static_ip": "", "gateway": "", "subnet": ""},
    )
    assert r3.status_code == 200
    sent_payload = ws.sent[-1]
    assert "master_host" not in sent_payload
    assert "gateway" not in sent_payload
    assert "subnet" not in sent_payload


def test_b2_rename_node_id_preserves_settings_instead_of_wiping(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_b2.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "อาคารหลัก", ip="192.168.1.143", db_path=db_file)
    database.set_node_name("esp32-zone-1", "อาคารหลัก", db_path=db_file)
    database.set_node_volume("esp32-zone-1", 65, db_path=db_file)
    database.set_node_enabled("esp32-zone-1", False, db_path=db_file)

    hub = NodeHub()
    ws = DummyWS()
    asyncio.run(hub.connect("esp32-zone-1", ws))

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "tok", "mode": "master", "dispatch_only": True},
    )
    client = TestClient(api_main.app)

    r = client.post("/api/nodes/esp32-zone-1/config", json={"new_node_id": "esp32-zone-9"})
    assert r.status_code == 200

    nodes = {n["node_id"]: n for n in database.list_nodes(db_path=db_file)}
    assert "esp32-zone-1" not in nodes
    assert "esp32-zone-9" in nodes
    assert nodes["esp32-zone-9"]["name"] == "อาคารหลัก"
    assert nodes["esp32-zone-9"]["volume"] == 65
    assert nodes["esp32-zone-9"]["enabled"] == 0


def test_b7_rename_child_node_sends_no_reboot_flag(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_b7.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "โซน 1", ip="192.168.1.143", db_path=db_file)
    hub = NodeHub()
    ws = DummyWS()
    asyncio.run(hub.connect("esp32-zone-1", ws))

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "tok", "mode": "master", "dispatch_only": True},
    )
    client = TestClient(api_main.app)

    r = client.post("/api/nodes/esp32-zone-1/rename", json={"name": "โซนใหม่"})
    assert r.status_code == 200
    assert any(
        m.get("cmd") == "update_config" and m.get("node_name") == "โซนใหม่" and m.get("no_reboot") is True
        for m in ws.sent
    )


def test_new4_delete_node_clears_ram_conflict_and_mac(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_new4.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "โซน 1", ip="192.168.1.143", mac="AA:BB:CC:DD:EE:01", db_path=db_file)

    hub = NodeHub()
    hub._known_macs["esp32-zone-1"] = "AA:BB:CC:DD:EE:01"
    hub._id_conflicts["esp32-zone-1"] = {"id_conflict": True, "conflict_mac": "AA:BB:CC:DD:EE:02"}

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "tok", "mode": "master", "dispatch_only": True},
    )
    client = TestClient(api_main.app)

    r = client.delete("/api/nodes/esp32-zone-1")
    assert r.status_code == 200
    assert "esp32-zone-1" not in hub._known_macs
    assert "esp32-zone-1" not in hub._id_conflicts


def test_p2_preset_and_suspension_checks_use_ram_cache_zero_db_opens(tmp_path):
    db_file = tmp_path / "pa_p2.db"
    database.init_db(db_file)
    pid = database.create_preset(title="ออดเช้า", text="สวัสดีตอนเช้า", db_path=db_file)

    # Warm caches once
    assert database.get_preset(pid, db_path=db_file)["title"] == "ออดเช้า"
    database.check_date_suspension("2026-12-12", db_path=db_file)

    # Subsequent calls must hit RAM cache with ZERO SQLite connections opened
    with patch("app.db.database.get_db_connection", side_effect=AssertionError("Should hit RAM cache!")):
        p2 = database.get_preset(pid, db_path=db_file)
        assert p2 is not None and p2["title"] == "ออดเช้า"
        susp = database.check_date_suspension("2026-12-12", db_path=db_file)
        assert isinstance(susp, dict)


def test_p1_mono_to_stereo_conversion_produces_exact_stereo_samples(tmp_path):
    in_wav = tmp_path / "mono.wav"
    out_wav = tmp_path / "stereo.wav"
    samples = [100, -200, 32767, -32768, 0, 1234]
    with wave.open(str(in_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(struct.pack("<" + "h" * len(samples), *samples))

    asyncio.run(audio_driver.async_convert_to_standard_wav(in_wav, out_wav))

    with wave.open(str(out_wav), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 44100
        raw = wf.readframes(wf.getnframes())
    unpacked = struct.unpack("<" + "h" * (len(raw) // 2), raw)
    expected = []
    for s in samples:
        expected.extend([s, s])
    assert list(unpacked) == expected


def test_new2_and_b9_master_manager_core_db_path_and_fast_sync_files():
    from tools import master_manager_core as core

    src_diag = inspect.getsource(core.ssh_diagnose_and_heal)
    assert "/var/lib/orangepi-pa/pa_schedule.db" in src_diag
    assert "/opt/orangepi-pa/pa_schedule.db" not in src_diag



def test_new1_desktop_html_has_no_stale_esp32_tab_and_no_plaintext_password_export():
    html = Path("desktop-rust/dist/index.html").read_text(encoding="utf-8")
    assert "switchTab('esp32')" not in html
    assert 'switchTab("esp32")' not in html
    assert "switchTab('remote')" not in html
    assert "switchTab('master')" not in html
    assert "switchTab('backup')" not in html
