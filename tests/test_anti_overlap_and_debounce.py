import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.api.main import app
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState


client = TestClient(app)


def test_instant_broadcast_rejects_when_engine_busy():
    fake_engine = MagicMock(spec=SchedulerEngine)
    fake_engine.current_state = SystemState.BROADCASTING
    fake_engine.broadcast_queue = asyncio.Queue()

    with patch("app.api.main.scheduler_engine.get_scheduler_engine", return_value=fake_engine):
        res = client.post(
            "/api/broadcast/instant",
            json={"text": "ทดสอบประกาศซ้อน", "voice": "female", "speed": "1.00x"},
        )
    assert res.status_code == 409, f"Expected 409 when engine busy, got {res.status_code}: {res.text}"
    assert "กำลัง" in res.json().get("detail", "")


def test_instant_broadcast_rejects_when_queue_non_empty():
    fake_engine = MagicMock(spec=SchedulerEngine)
    fake_engine.current_state = SystemState.STANDBY
    q = asyncio.Queue()
    q.put_nowait({"type": "instant"})
    fake_engine.broadcast_queue = q

    with patch("app.api.main.scheduler_engine.get_scheduler_engine", return_value=fake_engine):
        res = client.post(
            "/api/broadcast/now",
            json={"text": "ทดสอบคิวซ้อน", "voice": "female", "speed": "1.00x"},
        )
    assert res.status_code == 409, f"Expected 409 when queue non-empty, got {res.status_code}: {res.text}"


def test_test_pa_rejects_when_engine_busy():
    fake_engine = MagicMock(spec=SchedulerEngine)
    fake_engine.current_state = SystemState.WARMING_UP
    fake_engine.broadcast_queue = asyncio.Queue()

    with patch("app.api.main.scheduler_engine.get_scheduler_engine", return_value=fake_engine):
        res = client.post(
            "/api/broadcast/test-pa",
            json={"text": "ทดสอบเสียงตามสายซ้อน", "voice": "female", "speed": "1.00x"},
        )
    assert res.status_code == 409, f"Expected 409 when engine warming up, got {res.status_code}: {res.text}"


def test_test_pa_rejects_concurrent_request():
    fake_engine = MagicMock(spec=SchedulerEngine)
    fake_engine.current_state = SystemState.STANDBY
    fake_engine.broadcast_queue = asyncio.Queue()

    fake_relay = MagicMock()
    fake_audio = MagicMock()
    # Simulate playback lasting ~0.4s
    state = {"playing": True}

    def fake_play(_wav):
        state["playing"] = True
        return True

    def fake_is_playing():
        return state["playing"]

    fake_audio.play_wav.side_effect = fake_play
    fake_audio.is_playing.side_effect = fake_is_playing

    async def run_concurrent():
        import httpx

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            with patch("app.api.main.scheduler_engine.get_scheduler_engine", return_value=fake_engine), \
                 patch("app.api.main.tts_thai.synthesize_announcement", return_value={"audio_path": "dummy.wav", "audio_duration": 1.0}), \
                 patch("app.api.main.gpio_relay.get_relay", return_value=fake_relay), \
                 patch("app.api.main.audio_driver.get_audio_driver", return_value=fake_audio):
                t1 = asyncio.create_task(ac.post("/api/broadcast/test-pa", json={"text": "ชุดที่ 1"}))
                await asyncio.sleep(0.05)
                t2 = asyncio.create_task(ac.post("/api/broadcast/test-pa", json={"text": "ชุดที่ 2"}))
                r2 = await t2
                state["playing"] = False
                r1 = await t1
                return r1, r2

    r1, r2 = asyncio.run(run_concurrent())
    assert r1.status_code == 200, f"First test-pa should succeed, got {r1.status_code}: {r1.text}"
    assert r2.status_code == 409, f"Concurrent test-pa should return 409, got {r2.status_code}: {r2.text}"


def test_system_pause_idempotent_when_unchanged():
    with patch("app.api.main.database.get_master_pause", return_value=True), \
         patch("app.api.main.database.set_master_pause") as mock_set:
        res = client.post("/api/system/pause", json={"paused": True})
    assert res.status_code == 200
    assert res.json()["paused"] is True
    assert res.json().get("unchanged") is True
    mock_set.assert_not_called()
