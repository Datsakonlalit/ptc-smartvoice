import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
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


def test_upsert_node_persists_mac_address(tmp_path):
    db_file = tmp_path / "pa_mac.db"
    database.init_db(db_file)

    row = database.upsert_node(
        node_id="esp32-zone-1",
        name="โซน 1",
        ip="192.168.1.143",
        mac="AA:BB:CC:4B:12:78",
        db_path=db_file,
    )
    assert row["mac"] == "AA:BB:CC:4B:12:78"

    rows = database.list_nodes(db_path=db_file)
    assert len(rows) == 1
    assert rows[0]["mac"] == "AA:BB:CC:4B:12:78"


def test_node_hub_connect_closes_previous_socket_to_prevent_split_brain():
    hub = NodeHub()
    ws_old = DummyWS()
    ws_new = DummyWS()

    asyncio.run(hub.connect("esp32-zone-1", ws_old))
    asyncio.run(hub.connect("esp32-zone-1", ws_new))

    assert ws_old.closed is True
    assert ws_old.close_code == 4001
    assert hub._connections["esp32-zone-1"] is ws_new


def test_node_hub_detects_mac_id_conflict_and_merges_flag(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_conflict.db"
    database.init_db(db_file)
    orig_upsert = database.upsert_node
    monkeypatch.setattr(
        database,
        "upsert_node",
        lambda **kwargs: orig_upsert(**kwargs, db_path=db_file),
    )

    hub = NodeHub()
    hub.handle_register(
        "esp32-zone-1",
        {"name": "โซน 1", "ip": "192.168.1.143", "mac": "AA:BB:CC:DD:EE:01"},
        client_ip="192.168.1.143",
    )
    # Different physical board registers with the same node_id
    hub.handle_register(
        "esp32-zone-1",
        {"name": "โซน 1", "ip": "192.168.1.144", "mac": "AA:BB:CC:DD:EE:02"},
        client_ip="192.168.1.144",
    )

    merged = hub.merge_live_node({"node_id": "esp32-zone-1", "name": "โซน 1"})
    assert merged.get("id_conflict") is True
    assert merged.get("conflict_mac") == "AA:BB:CC:DD:EE:01"


def test_rename_child_node_rejects_duplicate_and_syncs_nvs(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_rename.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "โซน 1", ip="192.168.1.143", db_path=db_file)
    database.upsert_node("esp32-zone-2", "โซน 2", ip="192.168.1.144", db_path=db_file)

    hub = NodeHub()
    ws2 = DummyWS()
    asyncio.run(hub.connect("esp32-zone-2", ws2))

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )

    client = TestClient(api_main.app)

    # Duplicate name (case-insensitive / trimmed) must be rejected with 409
    r_dup = client.post("/api/nodes/esp32-zone-2/rename", json={"name": "  โซน 1  "})
    assert r_dup.status_code == 409

    # Valid rename succeeds and pushes node_name down to online ESP32 NVS
    r_ok = client.post("/api/nodes/esp32-zone-2/rename", json={"name": "โซน 2 อาคารใหม่"})
    assert r_ok.status_code == 200
    assert r_ok.json()["name"] == "โซน 2 อาคารใหม่"
    assert any(
        msg.get("cmd") == "update_config" and msg.get("node_name") == "โซน 2 อาคารใหม่"
        for msg in ws2.sent
    )


def test_push_node_config_rejects_duplicate_static_ip_and_renames_node_id_cleanly(tmp_path, monkeypatch):
    db_file = tmp_path / "pa_cfg.db"
    database.init_db(db_file)
    database.upsert_node("esp32-zone-1", "โซน 1", ip="192.168.1.143", db_path=db_file)
    database.upsert_node("esp32-zone-2", "โซน 2", ip="192.168.1.144", db_path=db_file)

    hub = NodeHub()
    ws2 = DummyWS()
    asyncio.run(hub.connect("esp32-zone-2", ws2))

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )

    client = TestClient(api_main.app)

    # Protected board IP must be rejected
    r_prot = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"ip_mode": "static", "static_ip": "192.168.100.254"},
    )
    assert r_prot.status_code in (400, 403, 409)

    # Duplicate IP already used by esp32-zone-1 must be rejected with 409
    r_dup_ip = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"ip_mode": "static", "static_ip": "192.168.1.143"},
    )
    assert r_dup_ip.status_code == 409

    # Duplicate new_node_id must be rejected with 409
    r_dup_id = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"new_node_id": "esp32-zone-1"},
    )
    assert r_dup_id.status_code == 409

    # Valid new_node_id sends node_id in WS payload and removes old SQLite row to prevent orphan
    r_id_ok = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"new_node_id": "esp32-zone-3"},
    )
    assert r_id_ok.status_code == 200
    assert any(msg.get("node_id") == "esp32-zone-3" for msg in ws2.sent)
    remaining_ids = [n["node_id"] for n in database.list_nodes(db_path=db_file)]
    assert "esp32-zone-2" not in remaining_ids


def test_build_esp32_provision_payload_resets_static_ip_for_new_board():
    from tools.master_manager_core import build_esp32_provision_payload

    payload = build_esp32_provision_payload(
        node_id="esp32-zone-2",
        node_name="โซน 2",
        oled_label="Z2",
        wifi_ssid="HOME_WIFI_2.4GHz",
        wifi_pass="secret",
        master_host="192.168.1.142",
        master_port=8000,
        node_token="tok123",
        reset_network_to_dhcp=True,
    )
    assert payload["cmd"] == "provision"
    assert payload["node_id"] == "esp32-zone-2"
    assert payload["node_name"] == "โซน 2"
    assert payload["oled_label"] == "Z2"
    assert payload["ip_mode"] == "dhcp"
    assert payload["static_ip"] == ""
