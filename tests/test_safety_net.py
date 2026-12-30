"""What must hold when things go badly wrong: no board, power cut, wrong clock, damaged database."""

import asyncio
import os
import sqlite3
from datetime import datetime, timedelta

import pytest

from app.core import config
from app.db import database
from app.hardware import rtc_time
from app.scheduler.scheduler_engine import SchedulerEngine


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "pa.db")
    database.init_db()
    yield tmp_path / "pa.db"
    database.invalidate_db_caches()


def add(minutes_ago, **extra):
    at = datetime.now() - timedelta(minutes=minutes_ago)
    return database.create_schedule(title="ก", message="ทดสอบ", scheduled_time=at, skip_guard=True, **extra)


def missed():
    return [row["details"] for row in database.get_audit_logs() if "SCHEDULE_MISSED" in row["action"]]


def test_announcements_missed_during_a_power_cut_are_reported_once(db):
    add(10)
    add(50)  # Before the cut
    add(5, is_enabled=0)
    database.set_system_state("scheduler_alive_at", (datetime.now() - timedelta(minutes=20)).isoformat())
    engine = SchedulerEngine(dispatch_only=True)
    asyncio.run(engine._watch_time(datetime.now()))
    asyncio.run(engine._watch_time(datetime.now()))
    assert len(missed()) == 1
    again = SchedulerEngine(dispatch_only=True)
    asyncio.run(again._watch_time(datetime.now()))
    assert len(missed()) == 1


def test_nothing_is_played_until_the_clock_is_confirmed(db, monkeypatch):
    add(0)
    known = [False]
    monkeypatch.setattr(rtc_time, "clock_is_trusted", lambda: known[0])
    engine = SchedulerEngine(dispatch_only=True)
    assert asyncio.run(engine.check_schedules_tick()) == []
    known[0] = True
    assert asyncio.run(engine.check_schedules_tick()) != []


def test_history_says_when_no_speaker_got_it(db):
    engine = SchedulerEngine(dispatch_only=True)
    database.upsert_node(node_id="z1", name="โซน 1") if hasattr(database, "upsert_node") else None
    ok, text = engine._describe_delivery("ก", {}, {}, [])
    assert not ok and "ไม่ออกลำโพง" in text
    ok, text = engine._describe_delivery("ก", {}, {"z1": True}, ["z1"])
    assert not ok and "เล่นไม่สำเร็จ" in text
    ok, text = engine._describe_delivery("ก", {"target_nodes": ["z1", "z2"]}, {"z1": True}, [])
    assert ok and "ไม่ถึง" in text


def test_damaged_database_is_replaced_by_the_newest_sound_copy(db):
    add(-60)
    assert database.backup_db() is not None
    for conn in list(database._ALL_POOLED_CONNS):
        conn.close()
    database._ALL_POOLED_CONNS.clear()
    database._THREAD_LOCAL_POOL.conns = {}
    for extra in ("-wal", "-shm"):
        if os.path.exists(f"{db}{extra}"):
            os.remove(f"{db}{extra}")
    db.write_bytes(os.urandom(8192))
    assert database.restore_db_if_damaged().startswith("pa-")
    assert sqlite3.connect(db).execute("select count(*) from schedules").fetchone()[0] == 1
    assert list(db.parent.glob("pa.db.damaged-*"))
    assert database.restore_db_if_damaged() is None


def test_items_saved_with_the_removed_college_voice_become_female(db):
    from app.audio import preset_pregen

    schedule = add(-60)
    preset = database.create_preset(title="ก", text="ทดสอบค่ะ", voice="female", speed=1.0)
    preset_id = preset["id"] if isinstance(preset, dict) else preset
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE schedules SET speaker_gender='college', audio_path='old.wav', is_ready=1")
        conn.execute("UPDATE presets SET voice='college', audio_status='generating' WHERE id=?", (preset_id,))
        conn.execute("INSERT OR REPLACE INTO system_state (key, value, updated_at) VALUES ('default_voice','college','x')")
    conn.close()
    database.invalidate_db_caches()
    database.init_db()
    database.invalidate_db_caches()
    assert [(s["speaker_gender"], s["audio_path"], s["is_ready"]) for s in database.list_schedules()] == [("female", None, 0)]
    saved = database.get_preset(preset_id)
    assert (saved["voice"], saved["audio_status"]) == ("female", "pending")
    assert database.get_app_settings()["default_voice"] == "female"
    assert preset_pregen._normalize_voice_name("college") == "th-TH-PremwadeeNeural"
    assert schedule


def test_stand_in_voice_is_replaced_when_the_main_voice_answers(db, tmp_path, monkeypatch):
    import wave

    from app.audio import tts_thai

    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")
    working = [False]

    def tone(path):
        import math
        import struct
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1), out.setsampwidth(2), out.setframerate(44100)
            out.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 20))) for i in range(44100)))
        return True

    async def edge(text, voice, rate, out, pitch=None):
        return working[0] and tone(out)

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", edge)
    monkeypatch.setattr(tts_thai, "_synthesize_gtts", lambda text, speed, out, voice_name=None: tone(out))
    add(-60)
    engine = SchedulerEngine(dispatch_only=True)

    async def prepare():
        engine.prepare_missing_audio()
        await asyncio.gather(*engine._presynth_tasks.values())
        return database.list_schedules()[0]["audio_path"]

    assert tts_thai.is_stand_in(asyncio.run(prepare()))
    working[0] = True
    final = asyncio.run(prepare())
    assert final and not tts_thai.is_stand_in(final)


def test_memory_is_read_on_old_kernels_too(tmp_path):
    from app.hardware.hardware_monitor import read_memory

    source = tmp_path / "meminfo"
    source.write_text("MemTotal: 506880 kB\nMemFree: 126976 kB\nBuffers: 20480 kB\nCached: 184320 kB\n")
    assert read_memory(source) == {"available_mb": 324, "total_mb": 495, "swap_free_mb": 0, "swap_total_mb": 0}
    source.write_text("MemTotal: 506880 kB\nMemFree: 1024 kB\nMemAvailable: 330752 kB\n")
    assert read_memory(source)["available_mb"] == 323


def test_code_page_of_ptc_voice_only_answers_its_own_window():
    from pathlib import Path

    from fastapi.testclient import TestClient

    from tools.code_server import create_app

    client = TestClient(create_app(Path(__file__).resolve().parents[1], "the-key", "the-token"), base_url="http://127.0.0.1:5000")
    good = {"X-Studio-Token": "the-token", "X-Code-Edit": "1"}
    assert client.get("/code").status_code == 403
    assert client.get("/code?key=wrong").status_code == 403
    page = client.get("/code?key=the-key")
    assert page.status_code == 200 and 'class="embedded"' in page.text
    assert "frame-ancestors http://tauri.localhost" in page.headers["content-security-policy"]
    assert client.get("/api/code/files", headers={"X-Code-Edit": "1"}).status_code == 403
    assert client.get("/api/code/files", headers=good | {"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/code/files", headers=good | {"Host": "evil.example"}).status_code == 403
    found = {f["path"] for f in client.get("/api/code/files", headers=good).json()["files"]}
    assert {"app/api/main.py", "desktop-rust/dist/index.html", "tools/safe_update.py"} <= found
    assert not any(p.startswith(("app/codeedit", "setup", "static/code")) or ".env" in p for p in found)
    assert "tools/code_server.py" not in found


def test_handover_bundle_has_no_passwords_and_stops_when_one_leaks(tmp_path):
    import zipfile

    from tools import make_handoff

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "a.py").write_text("x = 1")
    (tmp_path / ".env").write_text("NODE_TOKEN=abcdef123456\nADMIN_PASSWORD=\n")
    target = tmp_path / "dist" / "out.zip"
    assert make_handoff.make(tmp_path, target) == 1
    assert zipfile.ZipFile(target).namelist() == ["PTC-SmartVoice/app/a.py"]
    (tmp_path / "app" / "b.py").write_text("t = 'abcdef123456'")
    with pytest.raises(SystemExit, match="NODE_TOKEN"):
        make_handoff.make(tmp_path, target)


def test_ptc_voice_has_no_built_in_password():
    import re
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "desktop-rust/dist/index.html").read_text(encoding="utf-8")
    assert re.search(r'id="inputPass"[^>]*value=""', page)
