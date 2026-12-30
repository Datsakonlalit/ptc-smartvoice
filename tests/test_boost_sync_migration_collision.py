import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import wave

import pytest
from fastapi.testclient import TestClient

from app.api.main import app, _ensure_pa_idle
from app.core import config
from app.db.database import init_db
from app.services.node_hub import NodeHub, get_node_hub
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState
from tools import pa_bridge_worker


def _make_dummy_wav(path: Path, seconds: float = 1.5, rate: int = 16000) -> Path:
    nframes = int(seconds * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * nframes)
    return path


def test_node_hub_anti_collision_lifecycle():
    hub = NodeHub()
    ws1 = AsyncMock()
    ws2 = AsyncMock()
    asyncio.run(hub.connect("esp32-zone-1", ws1))
    asyncio.run(hub.connect("esp32-zone-2", ws2))

    assert not hub.has_active_broadcast()
    hub.register_dispatched_job("job-long-1", ["esp32-zone-1", "esp32-zone-2"], expected_duration_sec=300.0)
    assert hub.has_active_broadcast()

    # Only 1 of 2 finished -> still active (prevents collision with slower node)
    hub.handle_node_event("esp32-zone-1", "playback_done", {"job_id": "job-long-1"})
    assert hub.has_active_broadcast()

    # Both finished -> idle
    hub.handle_node_event("esp32-zone-2", "playback_done", {"job_id": "job-long-1"})
    assert not hub.has_active_broadcast()


def test_node_hub_emergency_stop_releases_collision_lock():
    hub = NodeHub()
    ws1 = AsyncMock()
    asyncio.run(hub.connect("esp32-zone-1", ws1))
    hub.register_dispatched_job("job-long-2", ["esp32-zone-1"], expected_duration_sec=600.0)
    assert hub.has_active_broadcast()

    asyncio.run(hub.dispatch_emergency_stop(epoch=7))
    assert not hub.has_active_broadcast()
    ws1.send_json.assert_awaited_once_with({"cmd": "emergency_stop", "epoch": 7})


def test_ensure_pa_idle_blocks_when_child_node_broadcasting():
    fake_engine = MagicMock(spec=SchedulerEngine)
    fake_engine.current_state = SystemState.STANDBY
    fake_engine.broadcast_queue = asyncio.Queue()

    hub = NodeHub()
    ws1 = AsyncMock()
    asyncio.run(hub.connect("esp32-zone-1", ws1))
    hub.register_dispatched_job("job-busy", ["esp32-zone-1"], expected_duration_sec=120.0)

    with patch("app.api.main.get_node_hub", return_value=hub):
        with pytest.raises(Exception) as exc_info:
            _ensure_pa_idle(fake_engine)
        assert getattr(exc_info.value, "status_code", None) == 409


def test_dispatch_only_engine_holds_broadcasting_until_node_done(tmp_path):
    wav_file = _make_dummy_wav(tmp_path / "long_test.wav", seconds=2.5)
    hub = NodeHub()
    ws1 = AsyncMock()

    async def _run():
        db_file = tmp_path / "test.db"
        init_db(db_path=db_file)
        await hub.connect("esp32-zone-1", ws1)
        engine = SchedulerEngine(
            relay=MagicMock(),
            audio_driver=MagicMock(),
            db_path=db_file,
            dispatch_only=True,
            prewarm_seconds=0.0,
        )

        async def fake_dispatcher(_wav_path, _sched):
            hub.register_dispatched_job("j1", ["esp32-zone-1"], expected_duration_sec=2.5)
            return {"esp32-zone-1": True}

        engine.set_broadcast_dispatcher(fake_dispatcher)
        item = {
            "type": "schedule",
            "schedule": {
                "id": 99,
                "title": "ทดสอบเสียงยาว",
                "audio_path": str(wav_file),
                "audio_duration": 0.5,  # stale DB value shorter than actual 2.5s WAV
                "repeat_pattern": "daily",
            },
            "prewarm_seconds": 0.0,
        }

        with patch("app.services.node_hub.get_node_hub", return_value=hub):
            task = asyncio.create_task(engine._process_queued_broadcast(item))
            await asyncio.sleep(0.35)
            # Engine must STILL be BROADCASTING (not prematurely STANDBY)
            assert engine.current_state == SystemState.BROADCASTING
            # Simulate node completing playback
            hub.handle_node_event("esp32-zone-1", "playback_done", {"job_id": "j1"})
            await asyncio.wait_for(task, timeout=5.0)
            assert engine.current_state == SystemState.STANDBY

    asyncio.run(_run())


def test_batch_repoint_endpoint_dispatches_to_all_online_nodes():
    hub = NodeHub()
    ws1 = AsyncMock()
    ws2 = AsyncMock()
    asyncio.run(hub.connect("esp32-zone-1", ws1))
    asyncio.run(hub.connect("esp32-zone-2", ws2))

    client = TestClient(app)
    api_key = config.load_runtime_config().get("pa_api_key", "")
    headers = {"X-API-Key": api_key} if api_key else {}
    with patch("app.api.main.get_node_hub", return_value=hub), \
         patch("app.api.main.database.log_audit"):
        res = client.post(
            "/api/nodes/batch-config",
            headers=headers,
            json={"master_host": "192.168.1.200", "node_token": "tok123"},
        )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["success"] is True
    assert data["ok_count"] == 2
    assert data["total_count"] == 2
    ws1.send_json.assert_awaited_once()
    ws2.send_json.assert_awaited_once()


def test_python_safety_guard_blocks_protected_board_on_new_ops():
    for op in ("rename_node", "delete_node", "batch_repoint_nodes", "esp32_direct_config", "esp32_flash_usb"):
        with pytest.raises(PermissionError):
            pa_bridge_worker._assert_not_protected_target(
                op, {"base_url": "http://192.168.100.254:8000", "ip": "192.168.100.254", "master_host": "192.168.100.254"}
            )
    with pytest.raises(PermissionError):
        pa_bridge_worker._assert_not_protected_target(
            "ssh_auto_setup_child", {"host": "192.168.1.150", "master_url": "http://192.168.100.254:8000"}
        )


def test_inflight_standby_heartbeat_does_not_break_anti_collision():
    hub = NodeHub()
    ws1 = AsyncMock()
    asyncio.run(hub.connect("esp32-zone-1", ws1))
    hub.register_dispatched_job("job-race-1", ["esp32-zone-1"], expected_duration_sec=180.0)
    assert hub.has_active_broadcast()

    # In-flight STANDBY heartbeat arrives 0.1s after dispatch -> MUST NOT release collision lock
    with patch("app.services.node_hub.database.update_node_heartbeat"):
        hub.handle_heartbeat("esp32-zone-1", {"state": "STANDBY", "relay": 0})
        assert hub.has_active_broadcast()

        # Once node enters BROADCASTING and later returns to STANDBY -> lock releases cleanly
        hub.handle_heartbeat("esp32-zone-1", {"state": "BROADCASTING", "relay": 1})
        assert hub.has_active_broadcast()
        hub.handle_heartbeat("esp32-zone-1", {"state": "STANDBY", "relay": 0})
        assert not hub.has_active_broadcast()


def test_desktop_ui_meets_design_and_safety_requirements():
    html = Path("desktop-rust/dist/index.html").read_text(encoding="utf-8")
    assert "confirm(" not in html
    assert "prompt(" not in html
    assert "v3.0" not in html.lower()
    assert "รุ่น 3.0" not in html
    assert "ผู้พัฒนาระบบ" in html
    assert "drawDitherBoardCanvas" in html
    assert "192.168.100.254" in html
    assert "doAutoDiscoverAndConnect" in html
    assert "doBatchRepointMaster" in html
    assert "doEmergencyDirectRepoint" in html
    assert "prevChecks" in html
    assert "isStandaloneMode" in html
    # Hardcoded 192.168.1.143 must not exist in Overview topology
    overview_section = html.split('id="tab-overview"', 1)[1].split('id="tab-remote"', 1)[0]
    assert "192.168.1.143" not in overview_section
