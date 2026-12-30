"""Automated Tests for Factory Reset (Database ID reset to 1, Audio File Cleanup, and UI Locking)."""

import os
from pathlib import Path
import pytest
from starlette.testclient import TestClient

from app.db import database
from app.api import main
from app.scheduler import scheduler_engine


@pytest.fixture
def client():
    return TestClient(main.app)


def test_database_factory_reset(tmp_path):
    """Verify database.factory_reset_database purges all tables, resets SQLite sequence, and next records get ID 1."""
    test_db = tmp_path / "factory_reset_unit.db"
    database.init_db(test_db)

    # 1. Populate tables with sample data
    p1 = database.create_preset(title="ทดสอบ 1", text="ข้อความ 1", db_path=test_db)
    p2 = database.create_preset(title="ทดสอบ 2", text="ข้อความ 2", db_path=test_db)
    s1 = database.create_schedule(
        title="ตาราง 1",
        message="ข้อความตาราง 1",
        scheduled_time="2026-11-24 08:00:00",
        db_path=test_db,
    )
    s2 = database.create_schedule(
        title="ตาราง 2",
        message="ข้อความตาราง 2",
        scheduled_time="2026-11-24 09:00:00",
        db_path=test_db,
    )
    h1 = database.create_holiday(name="วันหยุด 1", start_date="2026-12-05", end_date="2026-12-05", db_path=test_db)
    database.log_audit(actor="tester", action="TEST_ACTION", target="UNIT", status="OK", db_path=test_db)

    assert p1 == 1 or p1 > 0
    assert p2 == 2 or p2 > 1
    assert s2 == 2 or s2 > 1

    # 2. Run factory reset
    res = database.factory_reset_database(db_path=test_db)
    assert res["success"] is True

    # 3. Verify all operational tables are emptied
    assert len(database.list_presets(db_path=test_db)) == 0
    assert len(database.list_schedules(db_path=test_db)) == 0
    assert len(database.list_holidays(db_path=test_db)) == 0

    # 4. Verify auto-increment counters reset back to ID = 1 for newly inserted records
    new_p = database.create_preset(title="พรีเซ็ตแรกหลังรีเซ็ต", text="ข้อความเริ่มต้น", db_path=test_db)
    assert new_p == 1, f"Expected newly created preset ID to be 1, got {new_p}"

    new_s = database.create_schedule(
        title="ตารางแรกหลังรีเซ็ต",
        message="ข้อความแรก",
        scheduled_time="2026-11-25 10:00:00",
        db_path=test_db,
    )
    assert new_s == 1, f"Expected newly created schedule ID to be 1, got {new_s}"

    new_h = database.create_holiday(name="วันหยุดแรกหลังรีเซ็ต", start_date="2026-12-10", end_date="2026-12-10", db_path=test_db)
    assert new_h == 1, f"Expected newly created holiday ID to be 1, got {new_h}"


def test_api_factory_reset_validation(client):
    """Verify POST /api/system/factory-reset strictly rejects requests without confirm=true."""
    # Empty body
    res_empty = client.post("/api/system/factory-reset", json={})
    assert res_empty.status_code in (400, 422)
    assert "confirm" in res_empty.text.lower() or "ยืนยัน" in res_empty.text

    # confirm: false
    res_false = client.post("/api/system/factory-reset", json={"confirm": False})
    assert res_false.status_code == 400
    assert "confirm" in res_false.text.lower() or "ยืนยัน" in res_false.text


def test_api_factory_reset_execution_and_file_cleanup(client, tmp_path, monkeypatch):
    """Verify factory reset clears presets, schedules, purges audio_presets/ but preserves chime_intro."""
    # Pre-clean state
    database.factory_reset_database()

    # Ensure directories exist
    preset_dir = Path("audio_presets")
    preset_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = Path("audio_cache")
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 1. Create a dummy custom preset file and dummy tts cache file
    dummy_preset_file = preset_dir / "custom_test_sound.wav"
    dummy_preset_file.write_bytes(b"RIFF" + b"\x00" * 40)

    dummy_tts_file = cache_dir / "tts_temp_test.wav"
    dummy_tts_file.write_bytes(b"RIFF" + b"\x00" * 40)

    # Ensure system chime intro exists
    system_chime = cache_dir / "chime_intro.wav"
    if not system_chime.exists():
        system_chime.write_bytes(b"RIFF" + b"\x00" * 40)

    # Pre-populate database with a preset and schedule
    p_id = database.create_preset(title="ล้างทิ้ง", text="ล้างทิ้ง", audio_path=str(dummy_preset_file), is_audio_file=1)
    s_id = database.create_schedule(title="ตารางล้างทิ้ง", message="ข้อความ", scheduled_time="2026-11-26 12:00:00")

    # 2. Trigger factory reset via API
    res = client.post("/api/system/factory-reset", json={"confirm": True})
    assert res.status_code == 200, f"Factory reset failed: {res.text}"
    body = res.json()
    assert body["success"] is True

    # 3. Verify directory containers remain intact
    assert preset_dir.exists(), "audio_presets/ directory must remain intact"
    assert cache_dir.exists(), "audio_cache/ directory must remain intact"

    # 4. Custom preset file must be deleted, TTS temp file deleted, but chime_intro.wav PRESERVED!
    assert not dummy_preset_file.exists(), "Custom preset audio must be purged"
    assert not dummy_tts_file.exists(), "TTS temp files must be purged"
    assert system_chime.exists(), "System chime_intro.wav must NEVER be deleted"

    # 5. Database must be empty and newly inserted items start at ID = 1
    assert len(database.list_presets()) == 0
    assert len(database.list_schedules()) == 0

    first_preset = database.create_preset(title="รายการที่ 1 ของระบบ", text="ข้อความ 1")
    assert first_preset == 1, f"Expected first preset ID to be 1, got {first_preset}"


def test_frontend_factory_reset_ui():
    """Verify static/index.html includes factory reset button, 10s locked modal, and reset call."""
    with open("tests/_built/index.html", "r", encoding="utf-8") as f:
        html = f.read()

    # Settings screen trigger button
    assert 'id="btnOpenFactoryResetModal"' in html, "Must have trigger button in settings"
    assert "ล้างข้อมูลทั้งระบบ" in html

    # Modal container and elements
    assert 'id="factoryResetModalOverlay"' in html, "Must have factory reset modal overlay"
    assert 'id="btnConfirmFactoryReset"' in html, "Must have confirm button"
    assert 'id="btnCancelFactoryReset"' in html, "Must have cancel button"

    # 10s countdown logic
    assert "openFactoryResetModal" in html
    assert "closeFactoryResetModal" in html
    assert "confirmFactoryReset" in html
    assert "/api/system/factory-reset" in html

