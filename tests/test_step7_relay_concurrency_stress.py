"""Tests for Part 2.1 (Relay PA6 Timing), Part 2.2 (Queue Concurrency), & Fail-safe Behavior.

Covers:
1. Triple announcements scheduled at exact same minute (#1 -> 2.0s gap -> #2 -> 2.0s gap -> #3)
   with PA6 relay held HIGH continuously throughout.
2. Instant broadcast interrupting or queuing during active scheduled broadcast without ALSA collision.
3. Concurrent edit/delete/toggle/read requests under load without SQLite DB lock or corruption.
4. Fail-safe: Immediate PA6 drop to LOW and queue clearance upon Emergency Stop.
5. Fail-safe: Cold boot initialization enforces PA6 = LOW.
"""

import asyncio
from datetime import datetime, timedelta
import os
import sys
import time
from pathlib import Path
import pytest

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.db.database import init_db, create_schedule, get_schedule, update_schedule, delete_schedule, list_schedules, get_audit_logs
from app.hardware.gpio_relay import GPIORelayController
from app.audio.audio_driver import AudioDriver
from app.audio import tts_thai
from app.scheduler import scheduler_engine


@pytest.fixture(autouse=True)
def setup_test_env(tmp_path, monkeypatch):
    """Set up an isolated test environment for relay timing and concurrency testing."""
    test_db = tmp_path / "test_concurrency.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


@pytest.fixture
def rapid_engine(setup_test_env):
    """Create a SchedulerEngine instance configured for rapid concurrency testing."""
    relay = GPIORelayController(enable_watchdog=False, db_path=setup_test_env)
    audio = AudioDriver()
    engine = scheduler_engine.SchedulerEngine(
        relay=relay,
        audio_driver=audio,
        db_path=setup_test_env,
        prewarm_seconds=0.5,      # Fast test prewarm: 0.5s
        dac_wake_seconds=0.1,     # Fast test DAC wake: 0.1s
        cooldown_seconds=0.3,     # Fast test cooldown: 0.3s
        relay_hold_gap=180.0,
    )
    yield engine
    engine.shutdown()
    relay.cleanup()


def test_triple_schedule_same_minute_chaining(rapid_engine, setup_test_env, tmp_path):
    """Verify 3 announcements at the exact same minute play sequentially (#1 -> 2.0s gap -> #2 -> 2.0s gap -> #3)
    with PA6 relay held HIGH continuously without dropping to 0 between jobs.
    """
    async def _run():
        engine = rapid_engine

        wav1 = tmp_path / "seq1.wav"
        wav2 = tmp_path / "seq2.wav"
        wav3 = tmp_path / "seq3.wav"
        tts_thai.generate_silence_wav(wav1, duration=0.4)
        tts_thai.generate_silence_wav(wav2, duration=0.4)
        tts_thai.generate_silence_wav(wav3, duration=0.4)

        now = datetime.now()
        target_t = now + timedelta(seconds=0.8)

        id1 = create_schedule(
            title="ประกาศที่ 1",
            message="ข้อความที่ 1",
            scheduled_time=target_t,
            audio_path=str(wav1),
            audio_duration=0.4,
            is_ready=1,
            is_enabled=1,
            queue_order=1,
            skip_guard=True,
            db_path=setup_test_env,
        )
        id2 = create_schedule(
            title="ประกาศที่ 2",
            message="ข้อความที่ 2",
            scheduled_time=target_t,
            audio_path=str(wav2),
            audio_duration=0.4,
            is_ready=1,
            is_enabled=1,
            queue_order=2,
            skip_guard=True,
            db_path=setup_test_env,
        )
        id3 = create_schedule(
            title="ประกาศที่ 3",
            message="ข้อความที่ 3",
            scheduled_time=target_t,
            audio_path=str(wav3),
            audio_duration=0.4,
            is_ready=1,
            is_enabled=1,
            queue_order=3,
            skip_guard=True,
            db_path=setup_test_env,
        )

        sched1 = get_schedule(id1, db_path=setup_test_env)
        sched2 = get_schedule(id2, db_path=setup_test_env)
        sched3 = get_schedule(id3, db_path=setup_test_env)

        # Enqueue all 3 jobs in order
        engine.enqueue_job(sched1, skip_prewarm=False)
        engine.enqueue_job(sched2, skip_prewarm=True)
        engine.enqueue_job(sched3, skip_prewarm=True)

        relay_samples = []
        observed_states = []

        def _state_listener(st, info):
            observed_states.append(st)

        engine.add_state_listener(_state_listener)

        # Total expected duration:
        # Prewarm (0.5s) + Job1 (0.4s) + Gap (2.0s) + Job2 (0.4s) + Gap (2.0s) + Job3 (0.4s) + Cooldown (0.3s) = ~6.0s
        for _ in range(70):
            relay_samples.append(engine.relay.read_back())
            await asyncio.sleep(0.1)

        # 1. Verify PA6 was turned ON
        assert 1 in relay_samples, "Relay PA6 was never turned ON!"

        # 2. Find range where relay is active
        first_on = relay_samples.index(1)
        last_on = len(relay_samples) - 1 - relay_samples[::-1].index(1)

        # 3. CRITICAL: Between first_on and last_on, relay must NEVER drop to 0!
        active_window = relay_samples[first_on:last_on + 1]
        assert len(active_window) >= 45, f"Active window too short: {len(active_window)} samples"
        zeroes_during_hold = [idx for idx, val in enumerate(active_window) if val == 0]
        assert not zeroes_during_hold, f"PA6 Relay toggled OFF at indices {zeroes_during_hold} during sequential hold!"

        # 4. After the full sequence and cooldown, PA6 must return to LOW (0)
        assert engine.relay.read_back() == 0, "Relay PA6 did not drop to LOW after final job completed!"
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        # 5. Verify audit logs reflect SMART_RELAY_HOLD active transitions
        logs = get_audit_logs(db_path=setup_test_env)
        hold_logs = [l for l in logs if "RELAY_HOLD" in l.get("action", "").upper()]
        assert len(hold_logs) >= 2, f"Expected at least 2 RELAY_HOLD audit logs for 3-job chain, got {len(hold_logs)}"

    asyncio.run(_run())


def test_instant_broadcast_queueing_during_scheduled_broadcast(rapid_engine, setup_test_env, tmp_path):
    """Verify an instant broadcast triggered while a scheduled announcement is playing
    is queued sequentially without ALSA collision, and plays smoothly after scheduled audio.
    """
    async def _run():
        engine = rapid_engine

        wav_sched = tmp_path / "sched_active.wav"
        wav_instant = tmp_path / "instant_active.wav"
        tts_thai.generate_silence_wav(wav_sched, duration=0.8)
        tts_thai.generate_silence_wav(wav_instant, duration=0.5)

        sched_id = create_schedule(
            title="รายการตามตาราง",
            message="กำลังออกอากาศตามตาราง",
            scheduled_time=datetime.now() + timedelta(seconds=1),
            audio_path=str(wav_sched),
            audio_duration=0.8,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )
        sched = get_schedule(sched_id, db_path=setup_test_env)

        # 1. Start scheduled job
        engine.enqueue_job(sched, skip_prewarm=False)

        # Wait until scheduled job reaches BROADCASTING
        for _ in range(20):
            if engine.current_state == scheduler_engine.SystemState.BROADCASTING:
                break
            await asyncio.sleep(0.05)

        assert engine.current_state == scheduler_engine.SystemState.BROADCASTING
        assert engine.relay.read_back() == 1

        # 2. Trigger instant broadcast while scheduled broadcast is currently playing
        instant_task = asyncio.create_task(
            engine.trigger_instant_broadcast(
                text="ประกาศด่วนแทรกคิว",
                mode="urgent",
                override_audio_path=str(wav_instant),
            )
        )

        # Allow scheduled job to finish and instant broadcast to execute
        res_instant = await instant_task
        assert res_instant is True

        # Wait for final cooldown
        await asyncio.sleep(0.5)
        assert engine.current_state == scheduler_engine.SystemState.STANDBY
        assert engine.relay.read_back() == 0

        # Verify both jobs logged as completed in audit logs
        logs = get_audit_logs(db_path=setup_test_env)
        completed_actions = [l for l in logs if l.get("action") == "JOB_COMPLETED"]
        assert len(completed_actions) >= 2

    asyncio.run(_run())


def test_concurrent_database_crud_stress_no_lock(setup_test_env):
    """Verify high-concurrency database operations (interleaved create, read, update, toggle, delete)
    execute without SQLite 'database is locked' errors under WAL mode.
    """
    async def _run():
        now = datetime.now()

        # Seed initial schedules
        initial_ids = []
        for i in range(8):
            sid = create_schedule(
                title=f"Initial Sched {i}",
                message=f"Message {i}",
                scheduled_time=now + timedelta(minutes=10 + i),
                audio_duration=2.0,
                is_ready=1,
                is_enabled=1,
                skip_guard=True,
                db_path=setup_test_env,
            )
            initial_ids.append(sid)

        errors = []

        async def worker_update(sid, idx):
            try:
                for round_num in range(5):
                    success = update_schedule(
                        sid,
                        title=f"Updated Title {sid} - r{round_num}",
                        speed=1.0 if round_num % 2 == 0 else 1.2,
                        queue_order=(round_num % 3) + 1,
                        skip_guard=True,
                        db_path=setup_test_env,
                    )
                    assert success is True
                    await asyncio.sleep(0.01)
            except Exception as e:
                errors.append(f"worker_update[{idx}]: {e}")

        async def worker_toggle(sid, idx):
            try:
                for round_num in range(5):
                    curr = get_schedule(sid, db_path=setup_test_env)
                    if curr:
                        new_state = 0 if curr["is_enabled"] == 1 else 1
                        update_schedule(sid, is_enabled=new_state, skip_guard=True, db_path=setup_test_env)
                    await asyncio.sleep(0.015)
            except Exception as e:
                errors.append(f"worker_toggle[{idx}]: {e}")

        async def worker_reader(idx):
            try:
                for _ in range(8):
                    items = list_schedules(db_path=setup_test_env)
                    assert isinstance(items, list)
                    logs = get_audit_logs(limit=20, db_path=setup_test_env)
                    assert isinstance(logs, list)
                    await asyncio.sleep(0.01)
            except Exception as e:
                errors.append(f"worker_reader[{idx}]: {e}")

        async def worker_create_delete(idx):
            try:
                for k in range(3):
                    new_id = create_schedule(
                        title=f"Ephemeral {idx}-{k}",
                        message="Temp message",
                        scheduled_time=now + timedelta(hours=1 + k),
                        audio_duration=1.5,
                        is_ready=1,
                        is_enabled=1,
                        skip_guard=True,
                        db_path=setup_test_env,
                    )
                    assert new_id > 0
                    await asyncio.sleep(0.01)
                    deleted = delete_schedule(new_id, db_path=setup_test_env)
                    assert deleted is True
            except Exception as e:
                errors.append(f"worker_create_delete[{idx}]: {e}")

        tasks = []
        # 8 update workers
        for i, sid in enumerate(initial_ids):
            tasks.append(worker_update(sid, i))
        # 4 toggle workers
        for i, sid in enumerate(initial_ids[:4]):
            tasks.append(worker_toggle(sid, i))
        # 5 reader workers
        for i in range(5):
            tasks.append(worker_reader(i))
        # 4 create/delete workers
        for i in range(4):
            tasks.append(worker_create_delete(i))

        # Run all 21 workers concurrently
        await asyncio.gather(*tasks)

        assert not errors, f"Database concurrency stress encountered errors: {errors}"

        # Verify final database integrity
        final_schedules = list_schedules(db_path=setup_test_env)
        assert len(final_schedules) == len(initial_ids)

    asyncio.run(_run())


def test_failsafe_emergency_stop_drops_relay_and_clears_queue(rapid_engine, setup_test_env, tmp_path):
    """Verify Emergency Stop instantly cuts PA6 to LOW, clears all queued broadcasts, and resets to STANDBY."""
    async def _run():
        engine = rapid_engine

        wav1 = tmp_path / "stop1.wav"
        wav2 = tmp_path / "stop2.wav"
        tts_thai.generate_silence_wav(wav1, duration=1.0)
        tts_thai.generate_silence_wav(wav2, duration=1.0)

        now = datetime.now()
        s1 = {"id": 101, "title": "Job 1", "audio_path": str(wav1), "audio_duration": 1.0}
        s2 = {"id": 102, "title": "Job 2", "audio_path": str(wav2), "audio_duration": 1.0}

        # Queue both jobs
        engine.enqueue_job(s1, skip_prewarm=False)
        engine.enqueue_job(s2, skip_prewarm=True)

        # Wait until relay powers ON and audio starts playing
        for _ in range(25):
            if engine.current_state in (scheduler_engine.SystemState.WARMING_UP, scheduler_engine.SystemState.BROADCASTING):
                break
            await asyncio.sleep(0.05)

        assert engine.relay.read_back() == 1

        # Trigger Emergency Stop
        res = await engine.emergency_stop(actor="safety_officer")
        assert res is True

        # Fail-safe assertions
        assert engine.relay.read_back() == 0, "Emergency Stop failed to drop PA6 relay to LOW!"
        assert engine.current_state == scheduler_engine.SystemState.STANDBY
        assert engine.broadcast_queue.empty(), "Broadcast queue was not cleared by Emergency Stop!"

        # Audit log verification
        logs = get_audit_logs(db_path=setup_test_env)
        assert any("EMERGENCY_STOP" in l.get("action", "").upper() for l in logs)

    asyncio.run(_run())


def test_failsafe_cold_boot_initial_relay_low(setup_test_env):
    """Verify system cold boot enforces PA6 relay LOW (0V) fail-safe state."""
    relay = GPIORelayController(enable_watchdog=False, db_path=setup_test_env)
    assert relay.read_back() == 0, "Cold boot relay failed to initialize in LOW state!"

    engine = scheduler_engine.SchedulerEngine(relay=relay, db_path=setup_test_env)
    assert engine.current_state == scheduler_engine.SystemState.STANDBY
    assert engine.relay.read_back() == 0

    relay.cleanup()
