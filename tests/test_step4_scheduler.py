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
from app.db.database import init_db, create_schedule, get_audit_logs, get_schedule
from app.hardware.gpio_relay import GPIORelayController
from app.audio.audio_driver import AudioDriver
from app.audio import tts_thai
from app.scheduler import scheduler_engine


@pytest.fixture(autouse=True)
def setup_test_env(tmp_path, monkeypatch):
    """Set up an isolated test environment for scheduler testing."""
    test_db = tmp_path / "test_scheduler.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


@pytest.fixture
def mock_engine(setup_test_env):
    """Create a SchedulerEngine instance configured for rapid testing."""
    relay = GPIORelayController(enable_watchdog=False, db_path=setup_test_env)
    audio = AudioDriver()
    engine = scheduler_engine.SchedulerEngine(
        relay=relay,
        audio_driver=audio,
        db_path=setup_test_env,
        prewarm_seconds=1.0,      # Fast test prewarm: 1.0s
        dac_wake_seconds=0.3,     # Fast test dac wake: 0.3s
        cooldown_seconds=0.4,     # Fast test cooldown: 0.4s
        relay_hold_gap=180.0,
    )
    yield engine
    engine.shutdown()
    relay.cleanup()


def test_state_machine_cycle(mock_engine, setup_test_env, tmp_path):
    """Verify complete state transition cycle:

    STANDBY -> WARMING_UP -> AUDIO_LOCK -> BROADCASTING -> COOLDOWN -> STANDBY.
    """
    async def _run():
        engine = mock_engine
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        # Create dummy audio file
        dummy_wav = tmp_path / "dummy_cycle.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.8)

        now = datetime.now()
        sched_time = now + timedelta(seconds=1.5)

        sched_id = create_schedule(
            title="Cycle Test",
            message="ทดสอบวงจรสถานะ",
            scheduled_time=sched_time,
            audio_path=str(dummy_wav.resolve()),
            audio_duration=0.8,
            audio_hash="dummyhash",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )

        states_observed = []

        def state_listener(state, info):
            states_observed.append(state)

        engine.add_state_listener(state_listener)
        await engine.schedule_single_job(sched_id)

        # Allow async engine to cycle through all states (up to 5.0s if under system load)
        for _ in range(50):
            if engine.current_state == scheduler_engine.SystemState.STANDBY and scheduler_engine.SystemState.COOLDOWN in states_observed:
                break
            await asyncio.sleep(0.1)

        # Verify key states were traversed
        assert scheduler_engine.SystemState.WARMING_UP in states_observed
        assert scheduler_engine.SystemState.BROADCASTING in states_observed
        assert scheduler_engine.SystemState.COOLDOWN in states_observed
        assert engine.current_state == scheduler_engine.SystemState.STANDBY
        assert engine.relay.read_back() == 0

    asyncio.run(_run())


def test_smart_relay_hold(mock_engine, setup_test_env, tmp_path):
    """Verify Smart Relay Hold keeps PA6=HIGH continuously between closely spaced jobs."""
    async def _run():
        engine = mock_engine

        dummy_wav = tmp_path / "dummy_hold.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.5)

        now = datetime.now()
        t1 = now + timedelta(seconds=1.2)
        t2 = now + timedelta(seconds=2.8)  # Next job begins pre-warming shortly after job 1

        id1 = create_schedule(
            title="Job 1",
            message="คิวที่ 1",
            scheduled_time=t1,
            audio_path=str(dummy_wav),
            audio_duration=0.5,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )

        id2 = create_schedule(
            title="Job 2",
            message="คิวที่ 2",
            scheduled_time=t2,
            audio_path=str(dummy_wav),
            audio_duration=0.5,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )

        await engine.schedule_single_job(id1)
        await engine.schedule_single_job(id2)

        # Track relay states
        relay_samples = []
        for _ in range(35):
            relay_samples.append(engine.relay.read_back())
            await asyncio.sleep(0.1)

        # Once turned on, relay should NOT cut to 0 between jobs due to Smart Relay Hold
        ones_indices = [i for i, val in enumerate(relay_samples) if val == 1]
        assert len(ones_indices) > 5

        middle_samples = relay_samples[ones_indices[0]:ones_indices[-1]]
        assert all(val == 1 for val in middle_samples), "Relay toggled OFF between closely queued jobs!"

    asyncio.run(_run())


def test_instant_broadcast_urgent_and_queueing(mock_engine, setup_test_env, tmp_path):
    """Verify urgent instant broadcast triggers within short prewarm (5s) and completes."""
    async def _run():
        engine = mock_engine

        dummy_wav = tmp_path / "dummy_urgent.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.6)

        # Trigger urgent instant broadcast with fast prewarm
        task = asyncio.create_task(
            engine.trigger_instant_broadcast(
                text="ประกาศด่วนพิเศษ",
                voice="female",
                speed="1.00x",
                use_chime=False,
                mode="urgent",
                override_audio_path=str(dummy_wav),
            )
        )

        await asyncio.sleep(0.2)
        # Relay should immediately activate
        assert engine.relay.read_back() == 1

        await task
        # Post-cooldown relay returns to standby
        await asyncio.sleep(0.6)
        assert engine.current_state == scheduler_engine.SystemState.STANDBY
        assert engine.relay.read_back() == 0

    asyncio.run(_run())


def test_boot_recovery(mock_engine, setup_test_env, tmp_path):
    """Verify Boot Recovery immediately recovers relay state when started within [T - 60s, T)."""
    async def _run():
        engine = mock_engine

        dummy_wav = tmp_path / "dummy_boot.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.5)

        now = datetime.now()
        # Job was supposed to start prewarm at now - 0.5s, speech at now + 0.5s
        missed_prewarm_time = now + timedelta(seconds=0.6)

        sched_id = create_schedule(
            title="Boot Recovery Job",
            message="งานค้างระหว่างรีบูต",
            scheduled_time=missed_prewarm_time,
            audio_path=str(dummy_wav),
            audio_duration=0.5,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )

        # Perform boot recovery
        recovered_count = await engine.recover_on_boot()
        assert recovered_count >= 1

        # Relay should be powered on immediately for compensation
        assert engine.relay.read_back() == 1
        assert engine.current_state == scheduler_engine.SystemState.WARMING_UP

        # Wait for speech and cooldown to finish
        for _ in range(35):
            if engine.current_state == scheduler_engine.SystemState.STANDBY:
                break
            await asyncio.sleep(0.1)
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

    asyncio.run(_run())


def test_emergency_stop(mock_engine, setup_test_env):
    """Verify emergency stop instantly halts audio, drops PA6 to LOW, and resets to STANDBY."""
    async def _run():
        engine = mock_engine

        # Force system into WARMING_UP
        engine.relay.turn_on()
        engine.current_state = scheduler_engine.SystemState.WARMING_UP
        assert engine.relay.read_back() == 1

        # Trigger emergency stop
        res = await engine.emergency_stop(actor="test_admin")
        assert res is True
        assert engine.relay.read_back() == 0
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        # Verify audit log
        logs = get_audit_logs(db_path=setup_test_env)
        assert any("EMERGENCY_STOP" in l["action"].upper() for l in logs)

    asyncio.run(_run())


def test_concurrent_same_time_schedules_play_sequentially_with_relay_hold(mock_engine, setup_test_env, tmp_path):
    """Verify:
    a) 2 schedules set at the exact same time (e.g. 15:00:00) play sequentially with 2.0s transition gap
       without waiting for 15:02.
    b) PA6 relay is held open (read_back == 1, never drops to 0) between consecutive queued announcements.
    """
    async def _run():
        engine = mock_engine
        dummy_wav1 = tmp_path / "seq1.wav"
        dummy_wav2 = tmp_path / "seq2.wav"
        tts_thai.generate_silence_wav(dummy_wav1, duration=0.4)
        tts_thai.generate_silence_wav(dummy_wav2, duration=0.4)

        now = datetime.now()
        sched_time = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)

        id1 = create_schedule(
            title="ประกาศลำดับที่ 1",
            message="คิวที่หนึ่ง",
            scheduled_time=sched_time,
            audio_path=str(dummy_wav1),
            audio_duration=0.4,
            queue_order=1,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )
        id2 = create_schedule(
            title="ประกาศลำดับที่ 2",
            message="คิวที่สอง",
            scheduled_time=sched_time,
            audio_path=str(dummy_wav2),
            audio_duration=0.4,
            queue_order=2,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=setup_test_env,
        )

        job1 = get_schedule(id1, db_path=setup_test_env)
        job2 = get_schedule(id2, db_path=setup_test_env)

        # Enqueue both jobs into serialized broadcast queue
        loop = asyncio.get_running_loop()
        fut1 = loop.create_future()
        fut2 = loop.create_future()
        engine.enqueue_job(job1, skip_prewarm=True, future=fut1)
        engine.enqueue_job(job2, skip_prewarm=True, future=fut2)

        # Sample relay states during playback
        relay_samples = []
        async def _sampler():
            while not (fut1.done() and fut2.done()):
                relay_samples.append(engine.relay.read_back())
                await asyncio.sleep(0.05)

        t_start = time.time()
        sampler_task = asyncio.create_task(_sampler())

        await fut1
        t_finish_job1 = time.time()

        await fut2
        t_finish_job2 = time.time()
        await sampler_task

        total_elapsed = t_finish_job2 - t_start

        # a) Verify both completed sequentially without waiting for next minute
        assert fut1.result() is True
        assert fut2.result() is True
        assert 2.5 <= total_elapsed <= 5.5, f"Total playback time {total_elapsed:.2f}s should reflect 2.0s transition gap without waiting for 15:02"
        assert (t_finish_job1 - t_start) >= 2.0, "Job 1 did not wait for CHAIN_TRANSITION_GAP_SEC transition gap"

        # b) Verify PA6 relay was held open continuously (never toggled OFF to 0)
        assert len(relay_samples) > 10
        first_on_idx = next(i for i, r in enumerate(relay_samples) if r == 1)
        samples_during_run = relay_samples[first_on_idx:]
        assert all(r == 1 for r in samples_during_run), "PA6 relay toggled OFF between consecutive queued announcements!"

        # Check audit log contains RELAY_HOLD_ACTIVE
        logs = get_audit_logs(db_path=setup_test_env)
        assert any("RELAY_HOLD_ACTIVE" in l["action"] for l in logs)

    asyncio.run(_run())
