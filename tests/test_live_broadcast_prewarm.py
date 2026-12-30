import pytest
import asyncio
from fastapi.testclient import TestClient
from app.api.main import app, InstantBroadcastRequest
from app.scheduler import scheduler_engine
from app.scheduler.scheduler_engine import SystemState
from app.hardware import gpio_relay


@pytest.fixture
def client():
    return TestClient(app)


def test_instant_broadcast_request_schema():
    """Verify InstantBroadcastRequest defaults prewarm_seconds to 10.0 seconds."""
    req_default = InstantBroadcastRequest(text="ข้อความทดสอบ")
    assert req_default.prewarm_seconds == 10.0

    req_custom = InstantBroadcastRequest(text="ข้อความทดสอบ", prewarm_seconds=10.0)
    assert req_custom.prewarm_seconds == 10.0

    req_3s = InstantBroadcastRequest(text="ข้อความทดสอบ", prewarm_seconds=3.0)
    assert req_3s.prewarm_seconds == 3.0

    # Test bounds: prewarm_seconds should be between 0.0 and 60.0
    with pytest.raises(Exception):
        InstantBroadcastRequest(text="ข้อความทดสอบ", prewarm_seconds=-5.0)

    with pytest.raises(Exception):
        InstantBroadcastRequest(text="ข้อความทดสอบ", prewarm_seconds=120.0)


def test_telemetry_contains_remaining_prewarm_sec():
    """Verify get_realtime_status includes remaining_prewarm_sec."""
    engine = scheduler_engine.get_scheduler_engine()
    status = engine.get_realtime_status()
    assert "remaining_prewarm_sec" in status
    assert isinstance(status["remaining_prewarm_sec"], (int, float))


def test_skip_prewarm_api(client):
    """Verify POST /api/broadcast/skip-prewarm resets countdown in WARMING_UP or returns false in STANDBY."""
    engine = scheduler_engine.get_scheduler_engine()
    engine.current_state = SystemState.STANDBY
    engine.countdown_seconds = 0.0

    # In STANDBY, skip-prewarm should return success: False
    res = client.post("/api/broadcast/skip-prewarm")
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is False
    assert data["state"] == "STANDBY"

    # Simulate WARMING_UP
    engine.current_state = SystemState.WARMING_UP
    engine.countdown_seconds = 20.0

    res2 = client.post("/api/broadcast/skip-prewarm")
    assert res2.status_code == 200
    data2 = res2.json()
    assert data2["success"] is True
    assert engine.countdown_seconds == 0.0

    # Clean up state
    engine.current_state = SystemState.STANDBY


def test_broadcast_now_and_instant_endpoints(client, monkeypatch):
    """Verify both /api/broadcast/now and /api/broadcast/instant accept prewarm_seconds."""
    engine = scheduler_engine.get_scheduler_engine()
    triggered_jobs = []

    async def mock_trigger_instant(text, voice="female", speed="1.00x", use_chime=True, repeats=1, mode="standard", use_outro=True, override_audio_path=None, prewarm_seconds=20.0, **_):
        triggered_jobs.append({
            "text": text,
            "prewarm_seconds": prewarm_seconds,
            "mode": mode
        })
        return True

    monkeypatch.setattr(engine, "trigger_instant_broadcast", mock_trigger_instant)

    # Mock TTS synthesize
    monkeypatch.setattr("app.audio.tts_thai.synthesize_announcement", lambda **kwargs: {
        "audio_path": "audio_cache/test.wav",
        "audio_duration": 3.0
    })

    # Test /api/broadcast/instant
    payload_instant = {
        "text": "ประกาศด่วน instant",
        "prewarm_seconds": 10.0
    }
    res = client.post("/api/broadcast/instant", json=payload_instant)
    assert res.status_code == 200

    # Test /api/broadcast/now
    payload_now = {
        "text": "ประกาศด่วน now",
        "prewarm_seconds": 3.0
    }
    res_now = client.post("/api/broadcast/now", json=payload_now)
    assert res_now.status_code == 200


def test_emergency_stop_halts_prewarm(client):
    """Verify emergency stop resets WARMING_UP state, zeroes countdown, and turns off PA6."""
    engine = scheduler_engine.get_scheduler_engine()
    relay = gpio_relay.get_relay()

    # Put engine in WARMING_UP with active relay
    engine.current_state = SystemState.WARMING_UP
    engine.countdown_seconds = 18.5
    relay.turn_on()
    assert relay.is_on() is True

    # Call emergency stop
    res = client.post("/api/emergency-stop")
    assert res.status_code == 200
    assert res.json()["success"] is True

    # Verify relay is OFF and state is STANDBY and countdown is 0
    assert relay.is_on() is False
    assert engine.current_state == SystemState.STANDBY
    assert engine.countdown_seconds == 0.0


def test_skip_prewarm_method_transitions_countdown():
    """Verify skip_prewarm zeroes countdown_seconds and returns True only when in WARMING_UP."""
    engine = scheduler_engine.get_scheduler_engine()
    engine.current_state = SystemState.STANDBY
    engine.countdown_seconds = 0.0
    assert engine.skip_prewarm() is False

    engine.current_state = SystemState.WARMING_UP
    engine.countdown_seconds = 15.0
    assert engine.skip_prewarm() is True
    assert engine.countdown_seconds == 0.0
    engine.current_state = SystemState.STANDBY


def test_frontend_prewarm_and_skip_ui():
    """Verify static/index.html removes 4-level selector, locks prewarm to 10s, and keeps skip-prewarm button."""
    with open("tests/_built/index.html", "r", encoding="utf-8") as f:
        html = f.read()

    # The 4-level prewarm quick selector buttons MUST be removed
    assert 'btn-prewarm-opt' not in html, "4-level prewarm buttons should be removed per user request"
    assert 'data-sec="3"' not in html, "3s option should be removed"
    assert 'data-sec="30"' not in html, "30s option should be removed"

    # Locked 10s prewarm setting in JavaScript payload
    assert "prewarm_seconds: 10" in html, "Prewarm should be locked to 10 seconds"

    # Skip prewarm button in instantStatusBox remains available
    assert 'id="btnSkipPrewarm"' in html
    assert "ข้ามการรอ" in html or "พูดเลย" in html
    assert "skipPrewarmBroadcast" in html
    assert "/api/broadcast/skip-prewarm" in html

    # Countdown extraction must check top-level data.remaining_prewarm_sec or data.countdown_seconds and fallback to 10 (not 20)
    assert "data.remaining_prewarm_sec" in html or "data.countdown_seconds" in html
    assert "?? 20" not in html, "Should not fallback to 20 when locked to 10s"

    # Prewarm progress percentage must advance from 0% to 100% during WARMING_UP (not stuck at 0%)
    assert "prewarmPercent" in html
    assert "((totalPrewarm - cd) / totalPrewarm) * 100" in html


def test_instant_broadcast_countdown_starts_at_full_duration():
    """Verify that instant broadcast prewarm starts at the full 10.0s, not 5.0s."""
    engine = scheduler_engine.get_scheduler_engine()
    item = {
        "type": "instant",
        "schedule": {"title": "Test Instant", "message": "Hello"},
        "mode": "standard",
        "prewarm_seconds": 10.0,
        "skip_prewarm": False,
    }
    # Compute using engine logic
    if "prewarm_seconds" in item and item["prewarm_seconds"] is not None:
        total = float(item["prewarm_seconds"])
        # If engine was subtracting 5s dac_wake_time, it would be 5s.
        # It must be the full 10s.
        calc_countdown = engine.calculate_prewarm_countdown(item) if hasattr(engine, "calculate_prewarm_countdown") else None
    
    # We will test calculate_prewarm_countdown on engine
    assert hasattr(engine, "calculate_prewarm_countdown"), "Engine should have calculate_prewarm_countdown"
    cd = engine.calculate_prewarm_countdown(item)
    assert cd == 10.0, f"Expected countdown to start at 10.0, got {cd}"




