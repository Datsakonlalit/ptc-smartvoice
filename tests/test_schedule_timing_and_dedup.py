import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
import pytest

from app.core import config
from app.db import database
from app.scheduler import scheduler_engine
from app.scheduler.scheduler_engine import SchedulerEngine


@pytest.fixture
def test_db(tmp_path):
    db_file = tmp_path / "test_timing.db"
    database.init_db(db_file)
    return db_file


@pytest.fixture
def mock_relay():
    relay = MagicMock()
    relay._state = 0
    relay.is_on.side_effect = lambda: relay._state == 1
    relay.turn_on.side_effect = lambda: setattr(relay, "_state", 1)
    relay.turn_off.side_effect = lambda: setattr(relay, "_state", 0)
    relay.read_back.side_effect = lambda: relay._state
    return relay


@pytest.fixture
def mock_audio():
    audio = MagicMock()
    audio.play_wav.return_value = True
    audio.play_zero_pcm_warm.return_value = True
    return audio


def test_no_duplicate_enqueue_between_prewarm_and_broadcast(test_db, mock_relay, mock_audio):
    """Verify that during T-60s Prewarm and T=0 Broadcast, schedule is enqueued exactly ONCE."""
    async def _run():
        dummy_audio = config.AUDIO_CACHE_DIR / "dummy_test.wav"
        config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        dummy_audio.write_bytes(b"RIFF" + b"\x00" * 40)

        now_base = (datetime.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        sched_id = database.create_schedule(
            title="Test Once Schedule",
            message="ทดสอบตรงเวลาและไม่ซ้ำ",
            scheduled_time=now_base.isoformat(),
            repeat_pattern="once",
            specific_date=now_base.strftime("%Y-%m-%d"),
            audio_path=str(dummy_audio),
            audio_duration=2.0,
            is_enabled=1,
            is_ready=1,
            db_path=test_db,
        )

        engine = SchedulerEngine(relay=mock_relay, audio_driver=mock_audio, db_path=test_db)

        # Step 1: Tick at T-60s (09:59:00) -> Prewarm Window
        tick_prewarm = now_base - timedelta(seconds=60)
        res_prewarm = await engine.check_schedules_tick(simulated_now=tick_prewarm)

        assert len(res_prewarm) == 1
        assert res_prewarm[0]["action"] == "prewarm"
        assert mock_relay.is_on() is True
        # At T-60s, it MUST NOT be enqueued into broadcast_queue
        assert engine.broadcast_queue.qsize() == 0

        # Step 2: Tick in the middle of prewarm (09:59:30)
        res_mid = await engine.check_schedules_tick(simulated_now=tick_prewarm + timedelta(seconds=30))
        assert len(res_mid) == 0
        assert engine.broadcast_queue.qsize() == 0

        # Step 3: Tick at T=0 (10:00:00) -> Broadcast Window
        res_broadcast = await engine.check_schedules_tick(simulated_now=now_base)
        assert len(res_broadcast) == 1
        assert res_broadcast[0]["action"] == "broadcast"
        # It MUST be enqueued exactly once
        assert engine.broadcast_queue.qsize() == 1

        # Check database: last_played_at must be populated, and is_enabled must be 0 for 'once'
        updated_sched = database.get_schedule(sched_id, db_path=test_db)
        assert updated_sched.get("last_played_at") is not None
        assert updated_sched["is_enabled"] == 0

        # Step 4: Tick at T+1s (10:00:01) -> Must NOT re-trigger
        res_after = await engine.check_schedules_tick(simulated_now=now_base + timedelta(seconds=1))
        assert len(res_after) == 0
        assert engine.broadcast_queue.qsize() == 1

    asyncio.run(_run())


def test_idempotency_persists_across_restart(test_db, mock_relay, mock_audio):
    """Verify that if _fired_minute_keys is wiped (e.g. server reload), last_played_at prevents re-firing."""
    async def _run():
        dummy_audio = config.AUDIO_CACHE_DIR / "dummy_test.wav"
        config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        dummy_audio.write_bytes(b"RIFF" + b"\x00" * 40)

        now_base = (datetime.now() + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
        sched_id = database.create_schedule(
            title="Test Daily Idempotency",
            message="ทดสอบข้ามรีสตาร์ต",
            scheduled_time=now_base.isoformat(),
            repeat_pattern="daily",
            audio_path=str(dummy_audio),
            audio_duration=2.0,
            is_enabled=1,
            is_ready=1,
            db_path=test_db,
        )

        engine = SchedulerEngine(relay=mock_relay, audio_driver=mock_audio, db_path=test_db)

        # Trigger broadcast at T=0
        await engine.check_schedules_tick(simulated_now=now_base)
        assert engine.broadcast_queue.qsize() == 1

        # Simulate server restart / RAM wipe by clearing in-memory keys
        engine._fired_minute_keys.clear()

        # Tick at T+5s (still within 30s broadcast window)
        res = await engine.check_schedules_tick(simulated_now=now_base + timedelta(seconds=5))
        # Must NOT trigger again because last_played_at in DB matches today's HH:MM!
        assert len(res) == 0
        assert engine.broadcast_queue.qsize() == 1

    asyncio.run(_run())


def test_no_5s_delay_when_relay_already_on(test_db, mock_relay, mock_audio):
    """Verify that when relay PA6 is already ON, _process_queued_broadcast skips 5s sleep and 5s zero pcm."""
    async def _run():
        dummy_audio = config.AUDIO_CACHE_DIR / "dummy_test.wav"
        config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        dummy_audio.write_bytes(b"RIFF" + b"\x00" * 40)

        engine = SchedulerEngine(relay=mock_relay, audio_driver=mock_audio, db_path=test_db)

        # Pre-condition: Relay is already ON (warmed up)
        mock_relay.turn_on()
        assert mock_relay.is_on() is True

        item = {
            "type": "schedule",
            "schedule": {
                "id": 99,
                "title": "Instant Test",
                "audio_path": str(dummy_audio),
                "audio_duration": 0.1,
                "repeat_pattern": "daily",
            },
            "skip_prewarm": True,
        }

        loop = asyncio.get_running_loop()
        start_time = loop.time()
        play_called_time = None

        def _on_play_wav(path, *args, **kwargs):
            nonlocal play_called_time
            play_called_time = loop.time()
            return True

        mock_audio.play_wav.side_effect = _on_play_wav

        # Set short cooldown for test speed
        engine.cooldown_seconds = 0.1

        await engine._process_queued_broadcast(item)

        # Must start playing almost immediately (< 0.5s), NOT 5+ seconds!
        assert play_called_time is not None
        time_to_play = play_called_time - start_time
        assert time_to_play < 1.0, f"Audio took {time_to_play:.2f}s to start playing (expected < 1.0s)"

        # Verify play_zero_pcm_warm was NOT called with duration=5.0
        for call in mock_audio.play_zero_pcm_warm.call_args_list:
            duration_arg = call.kwargs.get("duration", call.args[0] if call.args else None)
            assert duration_arg != 5.0, f"play_zero_pcm_warm should not be called with 5.0s, got {duration_arg}"

    asyncio.run(_run())
