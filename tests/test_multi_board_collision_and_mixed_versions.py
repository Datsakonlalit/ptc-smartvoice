import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.api import main as api_main
from app.core import config
from app.db import database
from app.services.node_hub import NodeHub


def _init_temp_db(tmp_path: Path, monkeypatch) -> Path:
    db_path = tmp_path / "test_multi_board.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    database.init_db(db_path)
    return db_path


def test_classify_version_status_covers_all_cases():
    assert config.classify_version_status("3.2.0", "3.2.0") == "latest"
    assert config.classify_version_status("v3.2.0", "3.2.0") == "latest"
    assert config.classify_version_status("3.1.0", "3.2.0") == "outdated"
    assert config.classify_version_status("2.9.9", "3.2.0") == "outdated"
    assert config.classify_version_status("3.3.0", "3.2.0") == "ahead"
    assert config.classify_version_status("", "3.2.0") == "unknown"
    assert config.classify_version_status(None, "3.2.0") == "unknown"
    assert config.is_version_outdated("3.1.0", "3.2.0") is True
    assert config.is_version_outdated("", "3.2.0") is True
    assert config.is_version_outdated("3.2.0", "3.2.0") is False
    assert config.is_version_outdated("3.3.0", "3.2.0") is False


def test_node_hub_id_conflict_persists_across_flap_and_detects_legacy_no_mac(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    hub = NodeHub()

    ws_a = AsyncMock()
    ws_b = AsyncMock()

    async def _scenario():
        # Board A (new firmware with MAC) connects as esp32-zone-1 from .143
        await hub.connect("esp32-zone-1", ws_a)
        hub.handle_register(
            "esp32-zone-1",
            {"name": "Zone 1", "ip": "192.168.1.143", "mac": "AA:BB:CC:DD:EE:01", "fw_version": "3.2.0"},
            client_ip="192.168.1.143",
        )
        assert not hub.merge_live_node({"node_id": "esp32-zone-1", "ip": "192.168.1.143"}).get("id_conflict")

        # Board B (different MAC) kicks Board A with same node_id from .144
        await hub.connect("esp32-zone-1", ws_b)
        ws_a.close.assert_awaited_once_with(code=4001)
        hub.handle_register(
            "esp32-zone-1",
            {"name": "Zone 2", "ip": "192.168.1.144", "mac": "AA:BB:CC:DD:EE:02", "fw_version": "3.2.0"},
            client_ip="192.168.1.144",
        )
        merged = hub.merge_live_node({"node_id": "esp32-zone-1", "ip": "192.168.1.144"})
        assert merged.get("id_conflict") is True
        assert merged.get("conflict_ip") == "192.168.1.143"
        assert merged.get("conflict_ips") == ["192.168.1.143", "192.168.1.144"]

        # Board B re-registers again immediately — conflict flag must stay visible during hold window
        hub.handle_register(
            "esp32-zone-1",
            {"name": "Zone 2", "ip": "192.168.1.144", "mac": "AA:BB:CC:DD:EE:02", "fw_version": "3.2.0"},
            client_ip="192.168.1.144",
        )
        merged_after = hub.merge_live_node({"node_id": "esp32-zone-1", "ip": "192.168.1.144"})
        assert merged_after.get("id_conflict") is True

        # Legacy board without MAC kicking another board on a different IP must ALSO trigger id_conflict
        hub.clear_node_state("esp32-zone-legacy")
        ws_old = AsyncMock()
        ws_new = AsyncMock()
        await hub.connect("esp32-zone-legacy", ws_old)
        hub.handle_register(
            "esp32-zone-legacy",
            {"name": "Legacy 1", "ip": "192.168.1.150"},  # no mac, no fw_version
            client_ip="192.168.1.150",
        )
        await hub.connect("esp32-zone-legacy", ws_new)
        hub.handle_register(
            "esp32-zone-legacy",
            {"name": "Legacy 2", "ip": "192.168.1.151"},  # no mac, different IP after kick
            client_ip="192.168.1.151",
        )
        merged_legacy = hub.merge_live_node({"node_id": "esp32-zone-legacy", "ip": "192.168.1.151"})
        assert merged_legacy.get("id_conflict") is True
        assert merged_legacy.get("conflict_ip") == "192.168.1.150"

    asyncio.run(_scenario())


def test_api_nodes_and_public_overview_handle_mixed_versions_and_conflicts(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    hub = NodeHub()
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)

    # Insert 3 boards with mixed versions: latest, outdated, and legacy (empty fw_version)
    database.upsert_node("esp32-zone-1", "Zone 1 New", gpio_pin="GPIO7", ip="192.168.1.143", app_version="esp32c3-3.2.0", mac="AA:01", fw_version="3.2.0")
    database.upsert_node("esp32-zone-2", "Zone 2 Old", gpio_pin="GPIO7", ip="192.168.1.144", app_version="esp32c3-3.1.0", mac="AA:02", fw_version="3.1.0")
    database.upsert_node("esp32-zone-3", "Zone 3 Legacy", gpio_pin="GPIO7", ip="192.168.1.145", app_version="1.0.0", mac="", fw_version="")

    ws1, ws2 = AsyncMock(), AsyncMock()

    async def _connect():
        await hub.connect("esp32-zone-1", ws1)
        await hub.connect("esp32-zone-2", ws2)
        hub.handle_heartbeat("esp32-zone-1", {"state": "STANDBY", "relay": 0, "volume": 80, "fw_version": "3.2.0", "ip": "192.168.1.143"})
        hub.handle_heartbeat("esp32-zone-2", {"state": "STANDBY", "relay": 1, "volume": 75, "fw_version": "3.1.0", "ip": "192.168.1.144"})

    asyncio.run(_connect())

    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )

    client = TestClient(api_main.app)
    res_nodes = client.get("/api/nodes")
    assert res_nodes.status_code == 200
    body = res_nodes.json()
    assert body["total_count"] == 3
    assert body["online_count"] == 2
    assert body["mixed_versions"] is True
    assert body["outdated_count"] == 2
    assert body["conflict_count"] == 0

    by_id = {n["node_id"]: n for n in body["nodes"]}
    assert by_id["esp32-zone-1"]["version_status"] == "latest"
    assert by_id["esp32-zone-1"]["legacy_compat"] is False
    assert by_id["esp32-zone-2"]["version_status"] == "outdated"
    assert by_id["esp32-zone-2"]["legacy_compat"] is True
    assert by_id["esp32-zone-3"]["version_status"] == "unknown"
    assert by_id["esp32-zone-3"]["legacy_compat"] is True

    res_pub = client.get("/api/public/overview")
    assert res_pub.status_code == 200
    pub = res_pub.json()
    assert pub["total_nodes"] == 3
    assert pub["online_nodes"] == 2
    pub_by_id = {n["node_id"]: n for n in pub["nodes"]}
    assert pub_by_id["esp32-zone-1"]["version_status"] == "latest"
    assert pub_by_id["esp32-zone-2"]["update_available"] is True
    assert pub_by_id["esp32-zone-3"]["version_status"] == "unknown"


def test_desktop_and_web_ui_and_firmware_contracts():
    root = Path(__file__).resolve().parent.parent

    # 1. ESP32 firmware reports esp32c3- prefix in app_version so Web UI shows KB memory instead of MB disk
    fw_cpp = (root / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp").read_text(encoding="utf-8")
    assert 'doc["app_version"] = String("esp32c3-") + kFwVersion;' in fw_cpp
    assert 'doc["fw_version"] = FW_VERSION;' in fw_cpp

    # 2. Web Dashboard renders conflict badges, mixed-version banner, and robust isEsp32 detection
    web_html = (root / "tests" / "_built" / "index.html").read_text(encoding="utf-8")
    assert "รหัสโซนชนกัน!" in web_html
    assert "IP ซ้ำ!" in web_html
    assert "ตรวจพบบอร์ดลูกหลายเวอร์ชันทำงานร่วมกัน" in web_html
    assert 'String(n.node_id || "").toLowerCase().indexOf("esp32") === 0' in web_html

    # 3. Desktop UI deduplicates by IP (not node_id alone) and blocks Master routing when node_id collides
    desk_html = (root / "desktop-rust" / "dist" / "index.html").read_text(encoding="utf-8")
    assert "function buildChildBoardKey(n)" in desk_html
    assert "function getMergedChildBoards(nodes" in desk_html
    assert "function hasDuplicateNodeIdInFleet(nodeId)" in desk_html
    assert "if (cleanIp && hasDuplicateNodeIdInFleet(cleanId)) return false;" in desk_html
    assert "พบรหัสโซนซ้ำ! บังคับยิงตรงพอร์ต 8081" in desk_html
