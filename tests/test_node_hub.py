import asyncio
import hashlib
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from app.api import main as api_main
from app.core import config
from app.services.node_hub import NodeHub


class _FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)


def test_node_hub_reconnect_race_guard_and_parallel_dispatch():
    async def _run():
        hub = NodeHub()
        ws_old = _FakeWebSocket()
        ws_new = _FakeWebSocket()
        ws_zone2 = _FakeWebSocket()

        await hub.connect("zone-1", ws_old)
        await hub.connect("zone-1", ws_new)
        await hub.connect("zone-2", ws_zone2)

        assert hub.disconnect("zone-1", ws_old) is False
        assert "zone-1" in hub.get_online_node_ids()

        res = await hub.dispatch_emergency_stop(42)
        assert res == {"zone-1": True, "zone-2": True}
        assert ws_old.sent == []
        assert ws_new.sent == [{"cmd": "emergency_stop", "epoch": 42}]
        assert ws_zone2.sent == [{"cmd": "emergency_stop", "epoch": 42}]

        assert hub.disconnect("zone-1", ws_new) is True
        assert "zone-1" not in hub.get_online_node_ids()

    asyncio.run(_run())


def test_ws_node_auth_reconnect_and_audio_traversal(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setenv("NODE_TOKEN", "node-secret")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path)

    client = TestClient(api_main.app)

    r_no_token = client.get("/api/nodes/audio/" + ("a" * 64))
    assert r_no_token.status_code == 401

    r_bad_hex = client.get("/api/nodes/audio/not-a-valid-sha256", headers={"X-Node-Token": "node-secret"})
    assert r_bad_hex.status_code == 400

    r_traversal = client.get("/api/nodes/audio/..%2F..%2Fetc%2Fpasswd", headers={"X-Node-Token": "node-secret"})
    assert r_traversal.status_code in (400, 404)

    wav_bytes = b"RIFF0000WAVEfmt "
    digest = hashlib.sha256(wav_bytes).hexdigest()
    (tmp_path / f"{digest}.wav").write_bytes(wav_bytes)

    r_ok = client.get(f"/api/nodes/audio/{digest}", headers={"X-Node-Token": "node-secret"})
    assert r_ok.status_code == 200
    assert r_ok.content == wav_bytes

    with pytest.raises((WebSocketDisconnect, Exception)):
        with client.websocket_connect("/ws/node/zone-1", headers={"X-Node-Token": "wrong"}):
            pass

    with client.websocket_connect("/ws/node/zone-1", headers={"X-Node-Token": "node-secret"}) as ws:
        ws.send_json({"event": "register", "node_id": "zone-1", "name": "Zone 1", "gpio_pin": "PA20"})
        assert ws.receive_json()["cmd"] == "time_sync"
        ws.send_json({"event": "heartbeat", "relay": 0, "state": "STANDBY", "cpu_temp": 44.2, "disk_free_mb": 3500})
        assert ws.receive_json()["cmd"] == "heartbeat_ack"
        r_nodes = client.get("/api/nodes")
        assert r_nodes.status_code == 200
        nodes = r_nodes.json()["nodes"]
        assert any(n["node_id"] == "zone-1" and n["online"] is True for n in nodes)

        r_stop = client.post("/api/emergency-stop")
        assert r_stop.status_code == 200
        msg = ws.receive_json()
        assert msg["cmd"] == "emergency_stop"
        assert isinstance(msg["epoch"], int)


def test_node_toggle_relay_target_broadcast_and_ws_nodes_summary(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setenv("NODE_TOKEN", "node-secret")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path)

    wav_bytes = b"RIFF0000WAVEfmt "
    digest = hashlib.sha256(wav_bytes).hexdigest()
    wav_file = tmp_path / f"{digest}.wav"
    wav_file.write_bytes(wav_bytes)

    def _fake_synth(**kwargs):
        return {"audio_path": str(wav_file), "audio_duration": 1.2, "audio_hash": digest}

    async def _fake_trigger(**kwargs):
        return True

    monkeypatch.setattr(api_main.tts_thai, "synthesize_announcement", _fake_synth)
    engine = api_main.scheduler_engine.get_scheduler_engine()
    monkeypatch.setattr(engine, "trigger_instant_broadcast", _fake_trigger)

    client = TestClient(api_main.app)

    r_missing = client.post("/api/nodes/nonexistent-zone-999/toggle", json={"enabled": False})
    assert r_missing.status_code == 404

    with client.websocket_connect("/ws/node/zone-a", headers={"X-Node-Token": "node-secret"}) as ws_a:
        ws_a.send_json({"event": "register", "node_id": "zone-a", "name": "Zone A", "gpio_pin": "PA20"})
        assert ws_a.receive_json()["cmd"] == "time_sync"

        with client.websocket_connect("/ws/status") as ws_status:
            status_msg = ws_status.receive_json()
            assert "nodes_summary" in status_msg
            assert status_msg["nodes_summary"]["online"] >= 1
            assert status_msg["nodes_summary"]["total"] >= 1

        r_relay = client.post("/api/nodes/zone-a/relay", json={"state": 1})
        assert r_relay.status_code == 200
        assert r_relay.json()["dispatched"].get("zone-a") is True
        relay_frame = ws_a.receive_json()
        assert relay_frame == {"cmd": "relay_manual", "state": 1}

        r_bcast = client.post(
            "/api/broadcast/instant",
            json={"text": "test", "voice": "female", "speed": "1.00x", "target_nodes": ["zone-a"]},
        )
        assert r_bcast.status_code == 200
        assert r_bcast.json()["dispatched_nodes"].get("zone-a") is True
        play_frame = ws_a.receive_json()
        assert play_frame["cmd"] == "play_now"
        assert play_frame["sha256"] == digest
        assert play_frame["audio_url"] == f"/api/nodes/audio/{digest}"

        r_toggle = client.post("/api/nodes/zone-a/toggle", json={"enabled": False})
        assert r_toggle.status_code == 200
        assert r_toggle.json()["node_id"] == "zone-a"
        assert r_toggle.json()["enabled"] == 0
        assert client.post("/api/nodes/zone-a/toggle", json={"enabled": True}).status_code == 200


class _StalledWebSocket:
    async def send_json(self, data):
        await asyncio.sleep(5.0)


def test_slow_socket_timeout_isolated_and_dropped_plus_cached_nodes_summary(monkeypatch):
    async def _run():
        hub = NodeHub(send_timeout=0.05)
        ws_fast = _FakeWebSocket()
        ws_slow = _StalledWebSocket()
        await hub.connect("fast-1", ws_fast)
        await hub.connect("slow-1", ws_slow)

        res = await hub.dispatch_emergency_stop(99)
        assert res["fast-1"] is True
        assert res["slow-1"] is False
        assert ws_fast.sent == [{"cmd": "emergency_stop", "epoch": 99}]
        assert "fast-1" in hub.get_online_node_ids()
        assert "slow-1" not in hub.get_online_node_ids()

        list_calls = 0

        def _fake_list_nodes():
            nonlocal list_calls
            list_calls += 1
            return [{"node_id": "fast-1"}, {"node_id": "db-only-1"}]

        monkeypatch.setattr("app.services.node_hub.database.list_nodes", _fake_list_nodes)
        s1 = hub.get_nodes_summary(now=100.0)
        s2 = hub.get_nodes_summary(now=105.0)
        assert s1 == {"online": 1, "total": 2}
        assert s2 == {"online": 1, "total": 2}
        assert list_calls == 1

        s3 = hub.get_nodes_summary(now=115.0)
        assert s3 == {"online": 1, "total": 2}
        assert list_calls == 2

    asyncio.run(_run())


def test_ws_node_register_and_heartbeat_return_server_time_epoch(monkeypatch):
    monkeypatch.setenv("NODE_TOKEN", "node-secret")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    client = TestClient(api_main.app)

    with client.websocket_connect("/ws/node/zone-sync", headers={"X-Node-Token": "node-secret"}) as ws:
        ws.send_json({"event": "register", "node_id": "zone-sync", "name": "Zone Sync", "gpio_pin": "PA20"})
        reg_reply = ws.receive_json()
        assert reg_reply["cmd"] == "time_sync"
        assert isinstance(reg_reply["server_time_epoch"], (int, float))
        assert reg_reply["server_time_epoch"] > 1_000_000_000

        ws.send_json({"event": "heartbeat", "relay": 0, "state": "STANDBY", "cpu_temp": 42.0, "disk_free_mb": 3000})
        hb_reply = ws.receive_json()
        assert hb_reply["cmd"] == "heartbeat_ack"
        assert isinstance(hb_reply["server_time_epoch"], (int, float))
        assert hb_reply["server_time_epoch"] >= reg_reply["server_time_epoch"]


def test_delete_node_endpoint_disconnects_and_removes_from_db(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setenv("NODE_TOKEN", "node-secret")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    client = TestClient(api_main.app)

    assert client.delete("/api/nodes/nonexistent-delete-node").status_code == 404

    with client.websocket_connect("/ws/node/zone-del", headers={"X-Node-Token": "node-secret"}) as ws:
        ws.send_json({"event": "register", "node_id": "zone-del", "name": "Zone Delete", "gpio_pin": "PA20"})
        assert ws.receive_json()["cmd"] == "time_sync"
        assert "zone-del" in api_main.get_node_hub().get_online_node_ids()

        r_del = client.delete("/api/nodes/zone-del")
        assert r_del.status_code == 200
        assert r_del.json() == {"deleted": True, "node_id": "zone-del"}
        assert "zone-del" not in api_main.get_node_hub().get_online_node_ids()

    assert client.delete("/api/nodes/zone-del").status_code == 404
