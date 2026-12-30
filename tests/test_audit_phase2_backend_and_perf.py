"""Phase 2 TDD regression & performance tests: DB Pool, Scheduler, HAL & API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import types

from fastapi.testclient import TestClient
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.api import main as api_main
from app.core import config
from app.db import database
from app.hardware import gpio_relay, rtc_time
from app.scheduler import scheduler_engine


def _open_local_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_open = {**config.load_runtime_config(), "admin_password": "", "admin_password_hash": ""}
    monkeypatch.setattr(config, "load_runtime_config", lambda *a, **kw: cfg_open)


def test_put_holiday_endpoint_updates_holiday(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "p2_hol.db"
    database.init_db(db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    _open_local_auth(monkeypatch)

    hid = database.create_holiday("วันหยุดเดิม", "2026-05-01", "2026-05-01", "public", db_path=db_file)
    client = TestClient(api_main.app)
    res = client.put(
        f"/api/holidays/{hid}",
        json={
            "name": "วันหยุดแก้ไขแล้ว",
            "start_date": "2026-05-02",
            "end_date": "2026-05-03",
            "holiday_type": "special",
            "is_recurring": 1,
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "วันหยุดแก้ไขแล้ว"
    assert data["start_date"] == "2026-05-02"
    assert data["is_recurring"] == 1


def test_sync_chain_isolates_profiles_preserves_audio_presets_and_intentional_no_chime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p2_chain.db"
    database.init_db(db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)

    audio_file = tmp_path / "anthem.wav"
    audio_file.write_bytes(b"RIFF" + b"\x00" * 100)
    pid = database.create_preset(
        title="เพลงชาติ",
        text="",
        audio_path=str(audio_file),
        is_audio_file=1,
        duration=45.0,
        db_path=db_file,
    )

    t08 = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0).isoformat()
    # Schedule 1 in normal profile: audio-file preset, intentionally no chime/outro
    s1 = database.create_schedule(
        title="เพลงชาติ",
        message="[ไฟล์เสียง] เพลงชาติ",
        scheduled_time=t08,
        audio_path=str(audio_file),
        audio_duration=45.0,
        chime_rounds=0,
        use_outro=0,
        preset_id=pid,
        profile_name="ตารางเรียนปกติ",
        skip_guard=True,
        db_path=db_file,
    )
    # Schedule 2 at SAME 08:00 but in DIFFERENT profile (ตารางสอบ)
    s2 = database.create_schedule(
        title="เข้าห้องสอบ",
        message="ขอให้นักเรียนเข้าห้องสอบ",
        scheduled_time=t08,
        audio_path=str(tmp_path / "exam.wav"),
        audio_duration=10.0,
        chime_rounds=1,
        use_outro=1,
        profile_name="ตารางสอบ",
        skip_guard=True,
        db_path=db_file,
    )

    tts_called = []
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kw: (tts_called.append(kw), {"audio_path": "bad_tts.wav", "audio_duration": 5.0, "audio_hash": "x"})[1],
    )

    api_main.sync_chain_chimes_and_audio(db_path=db_file, unchain_restore=True)

    s1_after = database.get_schedule(s1, db_path=db_file)
    s2_after = database.get_schedule(s2, db_path=db_file)
    assert s1_after["audio_path"] == str(audio_file), "Audio-file preset schedule must NOT be overwritten by TTS"
    assert s1_after["chime_rounds"] == 0, "Standalone schedule with intentional no-chime must keep chime_rounds=0"
    assert s2_after["queue_order"] == 1, "Different profile at 08:00 must NOT be chained with ตารางเรียนปกติ"
    assert tts_called == []


def test_storage_delete_protects_chime_and_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir()
    (cache_dir / "chime_intro.wav").write_bytes(b"RIFF" + b"\x00" * 50)
    (cache_dir / "_metadata.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    _open_local_auth(monkeypatch)

    client = TestClient(api_main.app)
    r1 = client.post("/api/system/storage/delete", json={"file_key": "cache/chime_intro.wav"})
    r2 = client.post("/api/system/storage/delete", json={"file_key": "cache/_metadata.json"})
    assert r1.status_code == 403
    assert r2.status_code == 403
    assert (cache_dir / "chime_intro.wav").exists()
    assert (cache_dir / "_metadata.json").exists()


def test_realtime_status_uses_fast_cached_relay_state_and_live_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p2_relay.db"
    database.init_db(db_path=db_file)
    relay = gpio_relay.GPIORelayController(enable_watchdog=False, db_path=db_file)
    relay.set_pin_profile("PA6")

    read_calls = 0

    def spy_read_back():
        nonlocal read_calls
        read_calls += 1
        return 0

    monkeypatch.setattr(relay, "read_back", spy_read_back)
    eng = scheduler_engine.SchedulerEngine(db_path=db_file)
    eng.relay = relay

    status = eng.get_realtime_status()
    assert read_calls == 0, "get_realtime_status() must not block event loop calling relay.read_back()"
    assert status["gpio_pin"] == "PA6"
    assert status["relay_physical_pin"] == 7


def test_urgent_instant_broadcast_does_not_skip_prewarm_when_relay_was_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p2_urgent.db"
    database.init_db(db_path=db_file)
    relay = gpio_relay.GPIORelayController(enable_watchdog=False, db_path=db_file)
    eng = scheduler_engine.SchedulerEngine(db_path=db_file)
    eng.relay = relay
    eng._dispatch_only_override = False

    captured_items: list[dict] = []
    monkeypatch.setattr(eng, "_ensure_queue_worker", lambda: None)

    orig_put = eng.broadcast_queue.put_nowait

    def spy_put(item):
        captured_items.append(item)
        item["future"].set_result(True)
        orig_put(item)

    monkeypatch.setattr(eng.broadcast_queue, "put_nowait", spy_put)
    assert relay.is_on() is False
    asyncio.run(eng.trigger_instant_broadcast("ทดสอบด่วน", str(tmp_path / "a.wav"), 3.0, mode="urgent"))
    assert len(captured_items) == 1
    assert captured_items[0]["skip_prewarm"] is False, "Urgent mode must still run prewarm when relay started OFF"


def test_recover_on_boot_handles_daily_schedule_created_yesterday(tmp_path: Path) -> None:
    db_file = tmp_path / "p2_boot.db"
    database.init_db(db_path=db_file)
    now = datetime.now()
    # Daily schedule created 3 days ago whose HH:MM is 30s in the future today
    target_today = now + timedelta(seconds=30)
    created_past = (target_today - timedelta(days=3)).isoformat()
    database.create_schedule(
        title="ประจำวัน",
        message="ทดสอบ",
        scheduled_time=created_past,
        repeat_pattern="daily",
        skip_guard=True,
        db_path=db_file,
    )
    eng = scheduler_engine.SchedulerEngine(db_path=db_file)
    eng.relay = gpio_relay.GPIORelayController(enable_watchdog=False, db_path=db_file)
    eng._tick_running = True
    recovered = asyncio.run(eng.recover_on_boot())
    assert recovered == 1


def test_tick_prewarm_does_not_corrupt_active_broadcasting_state(tmp_path: Path) -> None:
    db_file = tmp_path / "p2_state.db"
    database.init_db(db_path=db_file)
    now = datetime.now().replace(microsecond=0)
    sched_time = (now + timedelta(seconds=30)).isoformat()
    database.create_schedule(
        title="ตารางถัดไป",
        message="ทดสอบ",
        scheduled_time=sched_time,
        repeat_pattern="daily",
        skip_guard=True,
        db_path=db_file,
    )
    eng = scheduler_engine.SchedulerEngine(db_path=db_file)
    eng.relay = gpio_relay.GPIORelayController(enable_watchdog=False, db_path=db_file)
    eng.relay.turn_on()
    active_job = {"title": "กำลังประกาศอยู่"}
    eng.current_job = active_job
    eng.current_state = scheduler_engine.SystemState.BROADCASTING

    asyncio.run(eng.check_schedules_tick(simulated_now=now))
    assert eng.current_state == scheduler_engine.SystemState.BROADCASTING
    assert eng.current_job is active_job


def test_daily_cache_cleanup_protects_metadata_and_locked_files(tmp_path: Path) -> None:
    db_file = tmp_path / "p2_clean.db"
    database.init_db(db_path=db_file)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    meta_file = cache_dir / "_metadata.json"
    locked_wav = cache_dir / "locked_audio.wav"
    locked_wav.write_bytes(b"RIFF" + b"\x00" * 1024)
    meta_file.write_text(json.dumps({"cache/locked_audio.wav": {"auto_delete": False}}), encoding="utf-8")

    # Age both files > 60 days
    old_ts = (datetime.now() - timedelta(days=60)).timestamp()
    import os
    os.utime(meta_file, (old_ts, old_ts))
    os.utime(locked_wav, (old_ts, old_ts))

    eng = scheduler_engine.SchedulerEngine(db_path=db_file)
    eng.daily_audio_cache_cleanup(max_idle_days=30, cache_dir=cache_dir)
    assert meta_file.exists(), "_metadata.json must never be deleted"
    assert locked_wav.exists(), "Files with auto_delete=False must never be deleted"


def test_window_guard_profile_isolation_and_rename_node_migrates_targets(tmp_path: Path) -> None:
    db_file = tmp_path / "p2_db.db"
    database.init_db(db_path=db_file)
    t_future = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    database.create_schedule(
        title="ปกติ",
        message="ทดสอบ",
        scheduled_time=t_future,
        audio_duration=10.0,
        profile_name="ตารางเรียนปกติ",
        target_nodes="esp32-old-1",
        skip_guard=True,
        db_path=db_file,
    )
    # Same time in DIFFERENT profile must NOT raise ScheduleConflictError
    assert database.check_schedule_window_guard(
        t_future,
        10.0,
        repeat_pattern="daily",
        profile_name="ตารางสอบ",
        db_path=db_file,
    ) is True

    # rename_node_id must migrate schedules.target_nodes
    database.upsert_node("esp32-old-1", "Zone Old", db_path=db_file)
    assert database.rename_node_id("esp32-old-1", "esp32-new-1", db_path=db_file) is True
    scheds = database.list_schedules(db_path=db_file)
    assert "esp32-new-1" in (scheds[0].get("target_nodes") or "")
    assert "esp32-old-1" not in (scheds[0].get("target_nodes") or "")


def test_get_init_bundle_uses_single_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "p2_bundle.db"
    database.init_db(db_path=db_file)
    conn_count = 0
    orig_get_conn = database.get_db_connection

    def counting_conn(*args, **kwargs):
        nonlocal conn_count
        conn_count += 1
        return orig_get_conn(*args, **kwargs)

    monkeypatch.setattr(database, "get_db_connection", counting_conn)
    bundle = database.get_init_bundle(db_path=db_file)
    assert "settings" in bundle and "schedule_profiles" in bundle
    assert conn_count == 1, f"Expected 1 connection in get_init_bundle(), got {conn_count}"


def test_rtc_http_time_sync_uses_stdlib_without_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SIMULATION", False)
    monkeypatch.setattr(rtc_time, "_fetch_sntp_utc", lambda timeout=2.0: None)
    set_called = []
    monkeypatch.setattr(rtc_time, "set_system_and_rtc_time", lambda dt: (set_called.append(dt), True)[1])

    # Block `requests` import to prove stdlib urllib.request is used
    monkeypatch.setitem(sys.modules, "requests", None)

    class _FakeResp:
        headers = {"Date": "Mon, 14 Dec 2026 06:00:00 GMT"}
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(rtc_time.urllib.request, "urlopen", lambda req, timeout=3.0: _FakeResp())
    ok, iso = rtc_time.sync_time_from_http()
    assert ok is True
    assert iso.startswith("2026-12-14T13:00:")
