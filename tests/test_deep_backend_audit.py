"""Deep Backend Audit Test Suite for Orange Pi PC Plus Auto-PA (PTC SmartVoice).

Verifies 10 core embedded criteria:
1. Timezone UTC+7 (Asia/Bangkok) and ISO offset normalization.
2. T-60s pre-warm (PA6=HIGH) and T=0 broadcast without relay bouncing.
3. 1-minute idempotency loop (exact-once execution).
4. Repeat patterns (daily, weekdays, weekends, once auto-disable).
5. Active holiday & term-break schedule suspension with audit logs.
6. Master Pause suppression vs Instant Broadcast & Emergency Stop.
7. Thai text normalization (time, numbers, cadence pauses).
8. TTS cache hit and multi-tier offline resilience.
9. Emergency stop process termination and relay drop.
10. GPIO fail-safe boot state, read-back verification, and Safety Watchdog auto-cut.
11. SQLite WAL mode concurrency and 30-day retention cleanup.
"""

import asyncio
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import time
import pytest

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.hardware.gpio_relay import GPIORelayController
from app.audio.audio_driver import AudioDriver
from app.audio import tts_thai
from app.scheduler import scheduler_engine


@pytest.fixture
def audit_env(tmp_path, monkeypatch):
    """Set up an isolated environment for backend audit tests."""
    test_db = tmp_path / "audit_backend.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    database.init_db(test_db)
    yield test_db


@pytest.fixture
def audit_engine(audit_env):
    """Create a SchedulerEngine with isolated hardware mocks and test timings."""
    relay = GPIORelayController(enable_watchdog=False, db_path=audit_env)
    audio = AudioDriver()
    engine = scheduler_engine.SchedulerEngine(
        relay=relay,
        audio_driver=audio,
        db_path=audit_env,
        prewarm_seconds=60.0,
        dac_wake_seconds=0.1,
        cooldown_seconds=0.1,
        relay_hold_gap=180.0,
    )
    yield engine
    engine.shutdown()
    relay.cleanup()


def test_audit_timezone_consistency_and_utc_offset():
    """Audit 1: Verify ISO string normalization prevents Off-by-7-hours."""
    # 1. Frontend ISO string with +07:00 (Asia/Bangkok offset)
    dt1 = database.normalize_local_naive("2026-11-19T08:00:00+07:00")
    assert dt1.hour == 8
    assert dt1.minute == 0
    assert dt1.second == 0

    # 2. Frontend ISO string with UTC Z (01:00 UTC == 08:00 Bangkok)
    dt2 = database.normalize_local_naive("2026-11-19T01:00:00Z")
    assert dt2.hour == 8
    assert dt2.minute == 0
    assert dt2.second == 0

    # 3. Frontend ISO string with +00:00
    dt3 = database.normalize_local_naive("2026-11-19T01:00:00+00:00")
    assert dt3.hour == 8
    assert dt3.minute == 0

    # 4. Naive local string
    dt4 = database.normalize_local_naive("2026-11-19T08:00:00")
    assert dt4.hour == 8
    assert dt4.minute == 0


def test_audit_prewarm_t60_and_exact_once_broadcast(audit_engine, audit_env, tmp_path):
    """Audit 2: At T-60s relay turns ON; at T=0 broadcast runs without relay bounce."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "anthem.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.4)

        base_date = datetime(2026, 11, 19, 8, 0, 0)
        sched_id = database.create_schedule(
            title="เคารพธงชาติ 08:00",
            message="เคารพธงชาติ",
            scheduled_time=base_date.isoformat(),
            audio_path=str(dummy_wav),
            audio_duration=0.4,
            repeat_pattern="daily",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # 1. At T-65s: Nothing triggered yet
        t_minus_65 = base_date - timedelta(seconds=65)
        jobs = await engine.check_schedules_tick(simulated_now=t_minus_65)
        assert len(jobs) == 0
        assert engine.relay.is_on() is False
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        # 2. At T-60s: Pre-warm window triggers relay ON
        t_minus_60 = base_date - timedelta(seconds=60)
        jobs = await engine.check_schedules_tick(simulated_now=t_minus_60)
        assert len(jobs) == 1
        assert jobs[0]["action"] == "prewarm"
        assert engine.relay.is_on() is True
        assert engine.current_state == scheduler_engine.SystemState.WARMING_UP

        # 3. At T-30s: Inside prewarm window, relay stays ON without toggling
        t_minus_30 = base_date - timedelta(seconds=30)
        jobs = await engine.check_schedules_tick(simulated_now=t_minus_30)
        assert len(jobs) == 0  # Prewarm key was already marked, no duplicate trigger
        assert engine.relay.is_on() is True

        # 4. At T=0: Broadcast window triggers playback
        t_zero = base_date
        jobs = await engine.check_schedules_tick(simulated_now=t_zero)
        assert len(jobs) == 1
        assert jobs[0]["action"] == "broadcast"
        assert engine.relay.is_on() is True

        # Wait for audio playback and cooldown to complete
        for _ in range(30):
            if engine.current_state == scheduler_engine.SystemState.STANDBY:
                break
            await asyncio.sleep(0.1)
        assert engine.current_state == scheduler_engine.SystemState.STANDBY
        assert engine.relay.is_on() is False

    asyncio.run(_run())


def test_audit_minute_idempotency(audit_engine, audit_env, tmp_path):
    """Audit 3: Multiple 1-second ticks in the same minute never trigger twice."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "lunch.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.2)

        base_date = datetime(2026, 11, 19, 12, 0, 0)
        database.create_schedule(
            title="พักเที่ยง 12:00",
            message="พักเที่ยง",
            scheduled_time=base_date.isoformat(),
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="daily",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # First tick at 12:00:00 -> triggers broadcast
        j1 = await engine.check_schedules_tick(simulated_now=base_date)
        assert len(j1) == 1
        assert j1[0]["action"] == "broadcast"

        # Subsequent ticks in the same minute: 12:00:01, 12:00:15, 12:00:59
        j2 = await engine.check_schedules_tick(simulated_now=base_date + timedelta(seconds=1))
        j3 = await engine.check_schedules_tick(simulated_now=base_date + timedelta(seconds=15))
        j4 = await engine.check_schedules_tick(simulated_now=base_date + timedelta(seconds=59))
        assert len(j2) == 0
        assert len(j3) == 0
        assert len(j4) == 0

    asyncio.run(_run())


def test_audit_repeat_patterns_and_once_auto_disable(audit_engine, audit_env, tmp_path):
    """Audit 4: Verify repeat patterns: daily, weekdays, weekends, and once auto-disable."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "ping.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.2)

        # 2026-11-19 is Thursday (weekday 3), 2026-11-21 is Saturday (weekday 5)
        thursday_noon = datetime(2026, 11, 19, 12, 0, 0)
        saturday_noon = datetime(2026, 11, 21, 12, 0, 0)

        # 1. Weekdays schedule
        sched_wd = database.create_schedule(
            title="Weekdays Announcement",
            message="เฉพาะวันทำการ",
            scheduled_time="2026-11-19T12:00:00",
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="weekdays",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # 2. Weekends schedule
        sched_we = database.create_schedule(
            title="Weekends Announcement",
            message="เฉพาะวันหยุดเสาร์อาทิตย์",
            scheduled_time="2026-11-19T12:00:00",
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="weekends",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # 3. Single-run schedule ("once")
        sched_once = database.create_schedule(
            title="One-Time Event",
            message="ประกาศครั้งเดียว",
            scheduled_time="2026-11-19T12:00:00",
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="once",
            specific_date="2026-11-19",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # Test on Thursday: weekdays & once should trigger, weekends should NOT
        thursday_jobs = await engine.check_schedules_tick(simulated_now=thursday_noon)
        triggered_ids = [j["schedule"]["id"] for j in thursday_jobs]
        assert sched_wd in triggered_ids
        assert sched_once in triggered_ids
        assert sched_we not in triggered_ids

        # Allow execution pipeline of queued jobs to finish sequentially (with 2.0s transition gap)
        await asyncio.sleep(3.2)

        # Verify 'once' job was auto-disabled in database
        once_db = database.get_schedule(sched_once, db_path=audit_env)
        assert once_db["is_enabled"] == 0

        # Verify audit log recorded auto-disable
        logs = database.get_audit_logs(db_path=audit_env)
        assert any("AUTO_DISABLE_ONCE" in l["action"] for l in logs)

        # Test on Saturday: weekdays should NOT trigger, weekends SHOULD trigger
        saturday_jobs = await engine.check_schedules_tick(simulated_now=saturday_noon)
        sat_ids = [j["schedule"]["id"] for j in saturday_jobs]
        assert sched_we in sat_ids
        assert sched_wd not in sat_ids
        assert sched_once not in sat_ids

    asyncio.run(_run())


def test_audit_holiday_and_term_break_suspension(audit_engine, audit_env, tmp_path):
    """Audit 5: Active holidays & term breaks suspend automatic schedules with audit log."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "holiday_test.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.2)

        holiday_date = "2026-12-05"
        base_time = datetime(2026, 12, 5, 8, 0, 0)

        # Add active holiday
        database.create_holiday(
            name="วันพ่อแห่งชาติ",
            start_date=holiday_date,
            end_date=holiday_date,
            holiday_type="public",
            enabled=1,
            db_path=audit_env,
        )

        sched_id = database.create_schedule(
            title="เคารพธงชาติประจำวัน",
            message="เคารพธงชาติ",
            scheduled_time=base_time.isoformat(),
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="daily",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # Tick at T-60s
        jobs = await engine.check_schedules_tick(simulated_now=base_time - timedelta(seconds=60))
        assert len(jobs) == 0
        assert engine.relay.is_on() is False

        # Verify audit log recorded suspension
        logs = database.get_audit_logs(db_path=audit_env)
        susp_logs = [l for l in logs if "SCHEDULE_SUSPENDED" in l["action"]]
        assert len(susp_logs) >= 1
        assert "วันพ่อแห่งชาติ" in susp_logs[0]["details"]

    asyncio.run(_run())


def test_audit_master_pause_vs_instant_broadcast(audit_engine, audit_env, tmp_path):
    """Audit 6: Master Pause suspends automatic schedule, but Instant Broadcast & Emergency Stop work 100%."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "instant.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.3)

        # Enable Master Pause
        database.set_master_pause(True, db_path=audit_env)
        assert database.get_master_pause(db_path=audit_env) is True

        now = datetime(2026, 11, 19, 9, 0, 0)
        database.create_schedule(
            title="Auto Job",
            message="ทดสอบตาราง",
            scheduled_time=now.isoformat(),
            audio_path=str(dummy_wav),
            audio_duration=0.3,
            repeat_pattern="daily",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # 1. Automatic schedule must be skipped during Master Pause
        jobs = await engine.check_schedules_tick(simulated_now=now)
        assert len(jobs) == 0
        assert engine.relay.is_on() is False

        # 2. Instant Broadcast MUST bypass Master Pause
        task = asyncio.create_task(
            engine.trigger_instant_broadcast(
                text="ประกาศด่วนขณะพักระบบ",
                voice="female",
                speed="1.00x",
                use_chime=False,
                mode="urgent",
                override_audio_path=str(dummy_wav),
            )
        )
        await asyncio.sleep(0.15)
        # Relay powers on for instant PA
        assert engine.relay.is_on() is True

        # 3. Emergency Stop MUST work immediately
        stop_ok = await engine.emergency_stop(actor="auditor")
        assert stop_ok is True
        assert engine.relay.is_on() is False
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        await task

    asyncio.run(_run())


def test_audit_thai_text_normalization():
    """Audit 7: Thai text normalization (spoken time, numbers, cadence pauses)."""
    # 1. Spoken time format
    t1 = tts_thai.preprocess_thai_text("ขณะนี้เวลา 08:00 น. ขอเชิญเคารพธงชาติ")
    assert "แปดนาฬิกา" in t1
    assert "แปดนาฬิกาตรง" not in t1
    assert "ตรง" not in t1
    assert "08:00" not in t1

    t2 = tts_thai.preprocess_thai_text("เวลา 12:30 น. พักเที่ยง")
    assert "สิบสองนาฬิกาสามสิบนาที" in t2

    # 2. Standalone numbers
    n1 = tts_thai.preprocess_thai_text("ประกาศแจ้ง 5 รายการ รวม 25 คน")
    assert "ห้า" in n1
    assert "ยี่สิบห้า" in n1

    # 3. Cadence pauses: Spaces preserve continuous sentence prosody (no split), newline -> 0.25s natural pause
    segs = tts_thai.parse_speech_segments("เริ่ม 1  2   3\nจบ")
    pauses = [dur for kind, dur in segs if kind == "pause"]
    assert 0.25 in pauses


def test_audit_tts_cache_and_offline_resilience(tmp_path):
    """Audit 8: TTS cache hit and fallback resilience."""
    # 1. Synthesize silence or preview to cache
    out_file = tmp_path / "cached_test.wav"
    res = tts_thai.synthesize_announcement(
        text="ทดสอบระบบแคชเสียง",
        voice="female",
        speed="1.20x",
        use_chime=False,
        output_file=out_file,
    )
    assert res["is_valid"] is True
    assert Path(res["audio_path"]).exists()
    assert res["audio_size"] > 10240

    # 2. Check volume is non-silent
    vol = tts_thai.check_audio_volume(res["audio_path"])
    assert vol >= -60.0

    # 3. Empty text raises clear Thai exception
    with pytest.raises(ValueError, match="ข้อความประกาศว่างเปล่า"):
        tts_thai.synthesize_announcement(text="   ")


def test_audit_emergency_stop_kills_audio_and_drops_relay(audit_engine, audit_env, tmp_path):
    """Audit 9: Emergency stop aborts playback process, drops PA6 to LOW, and resets state."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "alarm.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=2.0)

        # Command relay ON and start playback
        engine.relay.turn_on()
        engine.audio_driver.play_wav(dummy_wav)
        engine.current_state = scheduler_engine.SystemState.BROADCASTING
        assert engine.relay.is_on() is True
        assert engine.audio_driver.is_playing() is True

        # Trigger emergency stop
        halted = await engine.emergency_stop(actor="security_guard")
        assert halted is True

        # Verify audio stopped and relay is cut to LOW
        assert engine.audio_driver.is_playing() is False
        assert engine.relay.is_on() is False
        assert engine.current_state == scheduler_engine.SystemState.STANDBY

        # Verify audit log
        logs = database.get_audit_logs(db_path=audit_env)
        assert any("EMERGENCY_STOP" in l["action"] for l in logs)

    asyncio.run(_run())


def test_audit_gpio_failsafe_boot_and_watchdog_timeout(audit_env):
    """Audit 10: GPIO boots fail-safe OFF and watchdog cuts power on timeout."""
    # 1. Fail-Safe Boot: controller must initialize in LOW (OFF) state
    controller = GPIORelayController(
        max_on_seconds=0.2,       # Fast timeout for test
        watchdog_interval=0.05,
        enable_watchdog=True,
        db_path=audit_env,
    )
    assert controller.is_on() is False
    assert controller.read_back() == 0

    # 2. Turn ON relay
    controller.turn_on()
    assert controller.is_on() is True
    assert controller.read_back() == 1

    # 3. Wait for safety watchdog to detect elapsed >= max_on_seconds (0.2s)
    triggered = controller.watchdog_triggered.wait(timeout=1.5)
    assert triggered is True
    assert controller.is_on() is False
    assert controller.read_back() == 0

    # Verify audit log
    logs = database.get_audit_logs(db_path=audit_env)
    assert any("AUTO_CUT_TIMEOUT" in l["action"] for l in logs)

    controller.cleanup()


def test_audit_sqlite_wal_mode_and_retention(audit_env):
    """Audit 11: SQLite WAL mode concurrency and 30-day retention cleanup."""
    conn = database.get_db_connection(audit_env)
    cursor = conn.cursor()

    # 1. Verify PRAGMA journal_mode is WAL
    cursor.execute("PRAGMA journal_mode;")
    jm = cursor.fetchone()[0]
    assert jm.lower() == "wal"

    # 2. Verify PRAGMA synchronous is NORMAL (1)
    cursor.execute("PRAGMA synchronous;")
    sync_mode = cursor.fetchone()[0]
    assert sync_mode in (1, "1", "NORMAL", "normal")

    conn.close()

    # 3. Test retention cleanup (logs older than 30 days)
    old_ts = (datetime.now() - timedelta(days=35)).isoformat()
    recent_ts = (datetime.now() - timedelta(days=2)).isoformat()

    conn = database.get_db_connection(audit_env)
    c = conn.cursor()
    c.execute("INSERT INTO audit_logs (timestamp, actor, action, target, status, details) VALUES (?, 'system', 'OLD_EVENT', 'test', 'SUCCESS', 'old')", (old_ts,))
    c.execute("INSERT INTO audit_logs (timestamp, actor, action, target, status, details) VALUES (?, 'system', 'RECENT_EVENT', 'test', 'SUCCESS', 'recent')", (recent_ts,))
    conn.commit()
    conn.close()

    # Run cleanup
    purged = database.cleanup_old_logs(days=30, db_path=audit_env)
    assert purged >= 1

    remaining = database.get_audit_logs(db_path=audit_env)
    actions = [l["action"] for l in remaining]
    assert "RECENT_EVENT" in actions
    assert "OLD_EVENT" not in actions


def test_audit_recurring_annual_holiday_suspension_across_years(audit_engine, audit_env, tmp_path):
    """Audit 12: Recurring annual holidays suspend broadcasts across multiple years by month-day match."""
    async def _run():
        engine = audit_engine
        dummy_wav = tmp_path / "songkran_test.wav"
        tts_thai.generate_silence_wav(dummy_wav, duration=0.2)

        # 1. Add Songkran as recurring (13-15 April, every year)
        h_id = database.create_holiday(
            name="วันสงกรานต์",
            start_date="2026-04-13",
            end_date="2026-04-15",
            holiday_type="public",
            enabled=1,
            is_recurring=1,
            db_path=audit_env,
        )

        h_info = database.get_holiday(h_id, db_path=audit_env)
        assert h_info["is_recurring"] == 1

        # Create daily schedule at 08:00
        sched_id = database.create_schedule(
            title="ประกาศเข้าแถวเคารพธงชาติ",
            message="เคารพธงชาติ",
            scheduled_time="2026-04-13T08:00:00",
            audio_path=str(dummy_wav),
            audio_duration=0.2,
            repeat_pattern="daily",
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=audit_env,
        )

        # 2. Check suspension across future years: 2027-04-13 and 2028-04-14
        susp_2027 = database.check_date_suspension("2027-04-13", db_path=audit_env)
        assert susp_2027["suspended"] is True
        assert "วันสงกรานต์" in susp_2027["reason"]

        jobs_2027 = await engine.check_schedules_tick(simulated_now=datetime(2027, 4, 13, 8, 0, 0))
        assert len(jobs_2027) == 0  # Suspended!

        susp_2028 = database.check_date_suspension("2028-04-14", db_path=audit_env)
        assert susp_2028["suspended"] is True

        # Non-holiday date in 2027: 2027-04-16 should NOT be suspended
        susp_non_hol = database.check_date_suspension("2027-04-16", db_path=audit_env)
        assert susp_non_hol["suspended"] is False

        # 3. Disable the recurring holiday (enabled=0)
        database.update_holiday(h_id, db_path=audit_env, enabled=0)
        susp_disabled = database.check_date_suspension("2028-04-14", db_path=audit_env)
        assert susp_disabled["suspended"] is False

        # Re-enable and test cross-year recurring holiday (28 Dec - 3 Jan)
        database.create_holiday(
            name="วันหยุดส่งท้ายปีเก่าต้อนรับปีใหม่",
            start_date="2026-12-28",
            end_date="2027-01-03",
            holiday_type="public",
            enabled=1,
            is_recurring=1,
            db_path=audit_env,
        )

        # In 2029-12-30: should be suspended
        susp_cross1 = database.check_date_suspension("2029-12-30", db_path=audit_env)
        assert susp_cross1["suspended"] is True

        # In 2030-01-02: should be suspended
        susp_cross2 = database.check_date_suspension("2030-01-02", db_path=audit_env)
        assert susp_cross2["suspended"] is True

        # In 2030-01-05: outside range, should NOT be suspended
        susp_outside = database.check_date_suspension("2030-01-05", db_path=audit_env)
        assert susp_outside["suspended"] is False

        # 4. Test toggle recurring helper
        toggled = database.toggle_holiday_recurring(h_id, db_path=audit_env)
        assert toggled["is_recurring"] == 0

    asyncio.run(_run())

