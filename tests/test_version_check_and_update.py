import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.core import config
from app.db import database
from app.scheduler.scheduler_engine import SchedulerEngine
from app.services.node_hub import NodeHub


class DummyWS:
    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict] = []

    async def close(self, code: int = 1000) -> None:
        self.closed = True

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class DummyRelay:
    def is_on(self) -> bool:
        return False


class DummyAudioDriver:
    def is_playing(self) -> bool:
        return False


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "version_test.db"
    database.init_db(db_file)
    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )
    hub = NodeHub()
    engine = SchedulerEngine(
        relay=DummyRelay(),
        audio_driver=DummyAudioDriver(),
        db_path=db_file,
        dispatch_only=True,
    )
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(api_main.scheduler_engine, "get_scheduler_engine", lambda: engine)
    monkeypatch.setattr(api_main.gpio_relay, "get_relay", lambda: DummyRelay())
    return db_file, hub, engine


def test_version_constants_and_is_version_outdated():
    assert config.APP_VERSION == "3.2.0"
    assert config.LATEST_CHILD_FW_VERSION == "3.2.0"

    # Empty, None, or unknown must be treated as outdated
    assert config.is_version_outdated("", "3.2.0") is True
    assert config.is_version_outdated(None, "3.2.0") is True
    assert config.is_version_outdated("   ", "3.2.0") is True
    assert config.is_version_outdated("unknown", "3.2.0") is True

    # Lower semver versions are outdated
    assert config.is_version_outdated("3.1.9", "3.2.0") is True
    assert config.is_version_outdated("2.9.9", "3.2.0") is True
    assert config.is_version_outdated("v3.1.0", "3.2.0") is True
    assert config.is_version_outdated("3.1", "3.2.0") is True

    # Equal or newer versions are NOT outdated
    assert config.is_version_outdated("3.2.0", "3.2.0") is False
    assert config.is_version_outdated("v3.2.0", "3.2.0") is False
    assert config.is_version_outdated("3.2.1", "3.2.0") is False
    assert config.is_version_outdated("4.0.0", "3.2.0") is False


def test_ws_node_register_and_heartbeat_persist_fw_version(tmp_path, monkeypatch):
    db_file, hub, _ = _setup_env(tmp_path, monkeypatch)

    # Register node with fw_version
    row_new = hub.handle_register(
        "esp32-zone-1",
        {"name": "ตึก 1", "ip": "192.168.1.101", "fw_version": "3.2.0"},
        client_ip="192.168.1.101",
    )
    assert row_new["fw_version"] == "3.2.0"

    # Register legacy node without fw_version
    row_old = hub.handle_register(
        "esp32-zone-2",
        {"name": "ตึก 2", "ip": "192.168.1.102"},
        client_ip="192.168.1.102",
    )
    assert row_old["fw_version"] == ""

    # Heartbeat carrying fw_version updates both live telemetry and DB
    hub.handle_heartbeat(
        "esp32-zone-2",
        {"state": "STANDBY", "relay": 0, "ip": "192.168.1.102", "fw_version": "3.1.0"},
        client_ip="192.168.1.102",
    )
    live = hub.get_live_telemetry("esp32-zone-2")
    assert live is not None
    assert live["fw_version"] == "3.1.0"

    db_rows = {r["node_id"]: r for r in database.list_nodes(db_path=db_file)}
    assert db_rows["esp32-zone-1"]["fw_version"] == "3.2.0"
    assert db_rows["esp32-zone-2"]["fw_version"] == "3.1.0"


def test_health_summary_and_nodes_expose_version_and_outdated_nodes(tmp_path, monkeypatch):
    db_file, hub, _ = _setup_env(tmp_path, monkeypatch)

    # 3 nodes: zone-1 (3.2.0 up-to-date), zone-2 (3.1.0 outdated), zone-3 (missing fw_version -> outdated)
    hub.handle_register(
        "esp32-zone-1",
        {"name": "ตึกอำนวยการ", "ip": "192.168.1.101", "fw_version": "3.2.0"},
        client_ip="192.168.1.101",
    )
    hub.handle_register(
        "esp32-zone-2",
        {"name": "ตึกช่างยนต์", "ip": "192.168.1.102", "fw_version": "3.1.0"},
        client_ip="192.168.1.102",
    )
    hub.handle_register(
        "esp32-zone-3",
        {"name": "โรงอาหาร", "ip": "192.168.1.103"},
        client_ip="192.168.1.103",
    )
    asyncio.run(hub.connect("esp32-zone-1", DummyWS()))
    asyncio.run(hub.connect("esp32-zone-2", DummyWS()))

    client = TestClient(api_main.app)

    # 1. /api/nodes
    r_nodes = client.get("/api/nodes")
    assert r_nodes.status_code == 200
    nodes_by_id = {n["node_id"]: n for n in r_nodes.json()["nodes"]}
    assert nodes_by_id["esp32-zone-1"]["fw_version"] == "3.2.0"
    assert nodes_by_id["esp32-zone-1"]["latest_fw_version"] == "3.2.0"
    assert nodes_by_id["esp32-zone-1"]["update_available"] is False

    assert nodes_by_id["esp32-zone-2"]["fw_version"] == "3.1.0"
    assert nodes_by_id["esp32-zone-2"]["latest_fw_version"] == "3.2.0"
    assert nodes_by_id["esp32-zone-2"]["update_available"] is True

    assert nodes_by_id["esp32-zone-3"]["fw_version"] == ""
    assert nodes_by_id["esp32-zone-3"]["latest_fw_version"] == "3.2.0"
    assert nodes_by_id["esp32-zone-3"]["update_available"] is True

    # 2. /api/health
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["app_version"] == "3.2.0"
    assert h["latest_child_fw_version"] == "3.2.0"
    outdated_h = {o["node_id"]: o for o in h["outdated_nodes"]}
    assert set(outdated_h.keys()) == {"esp32-zone-2", "esp32-zone-3"}
    assert outdated_h["esp32-zone-2"] == {
        "node_id": "esp32-zone-2",
        "name": "ตึกช่างยนต์",
        "ip": "192.168.1.102",
        "fw_version": "3.1.0",
        "expected_version": "3.2.0",
    }
    assert outdated_h["esp32-zone-3"]["fw_version"] == ""
    assert outdated_h["esp32-zone-3"]["expected_version"] == "3.2.0"

    # 3. /api/remote/summary
    r_sum = client.get("/api/remote/summary")
    assert r_sum.status_code == 200
    s = r_sum.json()
    assert s["app_version"] == "3.2.0"
    assert s["latest_child_fw_version"] == "3.2.0"
    outdated_s = {o["node_id"]: o for o in s["outdated_nodes"]}
    assert set(outdated_s.keys()) == {"esp32-zone-2", "esp32-zone-3"}
