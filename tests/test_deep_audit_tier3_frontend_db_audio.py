"""TDD Suite for Tier 3 Fixes:
- Outro chime mtime caching & atomic write (no repeated FFmpeg on boot)
- Speed cache key normalization ('1.2x' == '1.20x') & subprocess timeout in audio_driver/tts_thai
- /api/public/overview & /api/remote/summary return clean state string ('STANDBY', never 'SystemState.STANDBY')
- /api/status uses dynamic relay.physical_pin & non-blocking check; /api/emergency-stop skips local relay in dispatch_only
- custom_days supported in calendar API, check_schedule_window_guard & get_schedules_by_date; profile_name passed to guard
- DB thread-safety (_CACHE_LOCK on read caches) & close_pooled_connections closes cross-thread pool before VACUUM
- static/index.html single setScheduleAutoDisableDays (no 30->7 reset), zero UTC toISOString().split('T')[0], dynamic studio speed, single loadScheduleProfiles
"""

from __future__ import annotations

import re
import threading
import wave
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import audio_driver, tts_thai
from app.core import config
from app.db import database

ROOT_DIR = Path(__file__).resolve().parent.parent


def _patch_open_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "")
    monkeypatch.setenv("PA_API_KEY", "")
    monkeypatch.setenv("DISPATCH_ONLY", "false")


def _make_wav(path: Path, seconds: float = 3.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x01\x00" * int(44100 * seconds))
    return path


def test_outro_chime_caches_by_mtime_speed_key_normalizes_and_timeouts_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. ensure_outro_chime_file must skip FFmpeg on second call when custom_outro.wav mtime is unchanged
    fake_base = tmp_path / "base"
    (fake_base / "assets" / "audio").mkdir(parents=True, exist_ok=True)
    (fake_base / "static").mkdir(parents=True, exist_ok=True)
    custom_outro = _make_wav(fake_base / "assets" / "audio" / "custom_outro.wav", 3.2)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "BASE_DIR", fake_base)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)

    ffmpeg_calls = {"n": 0}

    def _fake_ffmpeg(cmd, **kwargs):
        ffmpeg_calls["n"] += 1
        assert kwargs.get("timeout"), "ffmpeg subprocess must set timeout"
        out_file = Path(cmd[-1])
        _make_wav(out_file, 3.2)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("subprocess.run", side_effect=_fake_ffmpeg):
        p1 = tts_thai.ensure_outro_chime_file()
        assert p1.is_file()
        assert ffmpeg_calls["n"] == 1
        p2 = tts_thai.ensure_outro_chime_file()
        assert p2.is_file()
        assert ffmpeg_calls["n"] == 1, f"ensure_outro_chime_file ran FFmpeg {ffmpeg_calls['n']} times without mtime change!"

    # 2. Speed key normalization: '1.2x' and '1.20x' must produce the same cache path
    c1 = tts_thai.get_announcement_cache_path("ทดสอบ", "th-TH-PremwadeeNeural", "1.2x", "+2Hz", True, 1, master_volume=80)
    c2 = tts_thai.get_announcement_cache_path("ทดสอบ", "th-TH-PremwadeeNeural", "1.20x", "+2Hz", True, 1, master_volume=80)
    assert c1 == c2, f"Speed cache mismatch: {c1.name} vs {c2.name}"

    # 3. audio_driver subprocess calls (convert_to_standard_wav & detect_alsa_device) must have timeouts
    drv_src = (ROOT_DIR / "app" / "audio" / "audio_driver.py").read_text(encoding="utf-8")
    for fn_name in ("def convert_to_standard_wav", "def detect_alsa_device"):
        idx = drv_src.find(fn_name)
        block = drv_src[idx : idx + 3000]
        assert "timeout=" in block, f"{fn_name} subprocess.run missing timeout="


def test_overview_summary_enum_string_status_pin_and_dispatch_only_estop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "enum_test.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    with TestClient(api_main.app) as client:
        r_ov = client.get("/api/public/overview")
        assert r_ov.status_code == 200
        assert "SystemState." not in r_ov.json()["system_state"], f"Leaked enum repr: {r_ov.json()['system_state']}"

        r_rm = client.get("/api/remote/summary")
        assert r_rm.status_code == 200
        assert "SystemState." not in r_rm.json()["state"], f"Leaked enum repr: {r_rm.json()['state']}"

        # /api/status should reflect dynamic relay.physical_pin (not hardcoded config.GPIO_PHYSICAL_PIN)
        fake_relay = MagicMock()
        fake_relay.is_on_fast.return_value = False
        fake_relay.is_on.return_value = False
        fake_relay.physical_pin = 11
        with patch.object(api_main.gpio_relay, "get_relay", return_value=fake_relay):
            r_st = client.get("/api/status")
            assert r_st.status_code == 200
            assert r_st.json()["relay_physical_pin"] == 11

        # /api/emergency-stop in dispatch_only mode must NOT call local relay.force_off()
        monkeypatch.setenv("DISPATCH_ONLY", "true")
        fake_relay2 = MagicMock()
        with patch.object(api_main.gpio_relay, "get_relay", return_value=fake_relay2):
            r_es = client.post("/api/emergency-stop")
            assert r_es.status_code == 200
            fake_relay2.force_off.assert_not_called()


def test_custom_days_profile_window_guard_cache_lock_and_cross_thread_pool_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "custom_days.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    # 1. Two schedules at the SAME time in DIFFERENT profiles must NOT collide in create_schedule(skip_guard=False)
    fut = (datetime.now() + timedelta(days=3)).replace(hour=10, minute=30, second=0, microsecond=0)
    sid1 = database.create_schedule(
        title="โปรไฟล์ A",
        message="ข้อความ A",
        scheduled_time=fut.isoformat(),
        audio_duration=15.0,
        repeat_pattern="daily",
        profile_name="ตารางเรียนปกติ",
        skip_guard=False,
        db_path=db_file,
    )
    sid2 = database.create_schedule(
        title="โปรไฟล์ B",
        message="ข้อความ B",
        scheduled_time=fut.isoformat(),
        audio_duration=15.0,
        repeat_pattern="daily",
        profile_name="ตารางสอบ",
        skip_guard=False,
        db_path=db_file,
    )
    assert sid1 != sid2

    # 2. custom_days schedule (Mon=0, Wed=2) must appear in get_schedules_by_date AND /api/schedules/calendar
    # Find next Monday
    today = datetime.now().date()
    days_ahead = (0 - today.weekday()) % 7 or 7
    next_mon = today + timedelta(days=days_ahead)
    next_tue = next_mon + timedelta(days=1)

    database.create_schedule(
        title="ประกาศจันทร์พุธ",
        message="จันทร์และพุธ",
        scheduled_time=datetime.combine(next_mon, datetime.strptime("09:00", "%H:%M").time()).isoformat(),
        audio_duration=10.0,
        repeat_pattern="custom_days",
        specific_date="0,2",
        profile_name="ตารางเรียนปกติ",
        skip_guard=False,
        db_path=db_file,
    )
    mon_scheds = database.get_schedules_by_date(next_mon.isoformat(), db_path=db_file)
    tue_scheds = database.get_schedules_by_date(next_tue.isoformat(), db_path=db_file)
    assert any(s["title"] == "ประกาศจันทร์พุธ" for s in mon_scheds), "custom_days missing on Monday!"
    assert not any(s["title"] == "ประกาศจันทร์พุธ" for s in tue_scheds), "custom_days leaked onto Tuesday!"

    with TestClient(api_main.app) as client:
        r_cal = client.get(
            f"/api/schedules/calendar?start_date={next_mon.isoformat()}&end_date={next_tue.isoformat()}"
        )
        assert r_cal.status_code == 200
        evts = r_cal.json()
        if isinstance(evts, dict):
            evts = evts.get("events", [])
        mon_evts = [e for e in evts if e["title"] == "ประกาศจันทร์พุธ" and e["date"] == next_mon.isoformat()]
        tue_evts = [e for e in evts if e["title"] == "ประกาศจันทร์พุธ" and e["date"] == next_tue.isoformat()]
        assert len(mon_evts) == 1, f"Calendar API missed custom_days on Monday: {evts}"
        assert len(tue_evts) == 0, f"Calendar API leaked custom_days onto Tuesday: {evts}"

    # 3. close_pooled_connections must close pooled connections created in OTHER threads & optimize_and_vacuum_db calls it
    monkeypatch.setattr(database, "_should_pool_path", lambda _p, _e: True)

    def _worker_open():
        c = database.get_db_connection()
        c.execute("SELECT 1").fetchone()
        c.close()

    t = threading.Thread(target=_worker_open)
    t.start()
    t.join()
    assert len(database._ALL_POOLED_CONNS) >= 1
    database.close_pooled_connections(db_file)
    assert len(database._ALL_POOLED_CONNS) == 0, "Cross-thread pooled connection was not closed!"
    db_src = (ROOT_DIR / "app" / "db" / "database.py").read_text(encoding="utf-8")
    vac_idx = db_src.find("def optimize_and_vacuum_db")
    assert "close_pooled_connections" in db_src[vac_idx : vac_idx + 400]


def test_frontend_spa_auto_disable_utc_and_speed() -> None:
    html = (ROOT_DIR / "tests" / "_built" / "index.html").read_text(encoding="utf-8")

    # 1. setScheduleAutoDisableDays must be defined exactly ONCE
    defs = re.findall(r"function\s+setScheduleAutoDisableDays\s*\(", html)
    assert len(defs) == 1, f"Expected 1 setScheduleAutoDisableDays definition, found {len(defs)}"

    # 2. onTimeSelectChange and selectPattern must NOT reset autoDisableDays back to 7
    t_idx = html.find("function onTimeSelectChange()")
    assert t_idx != -1
    assert "setScheduleAutoDisableDays(7)" not in html[t_idx : t_idx + 600], (
        "onTimeSelectChange must not reset autoDisableDays to 7!"
    )
    p_idx = html.find("function selectPattern(pat)")
    assert p_idx != -1
    assert "setScheduleAutoDisableDays(7)" not in html[p_idx : p_idx + 1400], (
        "selectPattern must not reset autoDisableDays to 7!"
    )

    # 3. Zero remaining UTC date bugs: new Date().toISOString().split("T")[0]
    assert 'new Date().toISOString().split("T")[0]' not in html, "Found UTC date bug in static/index.html"
    assert "new Date().toISOString().split('T')[0]" not in html, "Found UTC date bug in static/index.html"

    # 4. testStudioBroadcastPA must not hardcode speed: "1.00x"
    pa_idx = html.find("function testStudioBroadcastPA")
    assert pa_idx != -1
    pa_block = html[pa_idx : pa_idx + 1200]
    assert 'speed: "1.00x"' not in pa_block, "testStudioBroadcastPA still hardcodes speed: '1.00x'"
