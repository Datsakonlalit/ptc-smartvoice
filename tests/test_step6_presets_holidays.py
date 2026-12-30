import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.hardware import gpio_relay
from app.api import main
from app.scheduler import scheduler_engine


@pytest.fixture
def test_db(tmp_path, monkeypatch):
    """Create isolated test database and audio cache."""
    db_file = tmp_path / "test_presets_holidays.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)

    database.init_db(db_file)
    yield db_file


@pytest.fixture
def client(test_db):
    """FastAPI TestClient fixture."""
    with TestClient(main.app) as c:
        yield c


def test_presets_crud_and_initial_seeds(test_db):
    """Verify presets table initializes with 3 default items and supports full CRUD."""
    # 1. Initial seeds
    presets = database.list_presets(test_db)
    assert len(presets) >= 3
    titles = [p["title"] for p in presets]
    assert "เคารพธงชาติเช้า" in titles
    assert "พักกลางวัน" in titles
    assert "เลิกเรียน/กลับบ้าน" in titles
    # All initial presets must have use_outro default to 1
    for p in presets:
        assert p.get("use_outro") == 1

    # 2. Create custom preset
    new_id = database.create_preset(
        title="ประกาศแจ้งเตือนไฟไหม้",
        text="ขณะนี้เกิดเหตุเพลิงไหม้ ขอให้ทุกท่านอพยพทันที",
        voice="female",
        speed=1.0,
        use_chime=1,
        repeats=2,
        use_outro=0,
        db_path=test_db,
    )
    assert new_id > 0

    p = database.get_preset(new_id, test_db)
    assert p is not None
    assert p["title"] == "ประกาศแจ้งเตือนไฟไหม้"
    assert p["repeats"] == 2
    assert p["use_outro"] == 0

    # 3. Update preset
    updated = database.update_preset(new_id, test_db, title="แจ้งเตือนเพลิงไหม้ด่วน", repeats=3, use_outro=1)
    assert updated is True
    p_up = database.get_preset(new_id, test_db)
    assert p_up["title"] == "แจ้งเตือนเพลิงไหม้ด่วน"
    assert p_up["repeats"] == 3
    assert p_up["use_outro"] == 1

    # 4. Delete preset
    deleted = database.delete_preset(new_id, test_db)
    assert deleted is True
    assert database.get_preset(new_id, test_db) is None


def test_holidays_seeding_and_crud(test_db):
    """Verify Thai public holidays seeding, custom holiday creation, toggle, and deletion."""
    # 1. Seed Thai public holidays
    inserted = database.seed_thai_public_holidays(2026, test_db)
    assert inserted >= 15

    # Seeding again for same year should not duplicate
    re_inserted = database.seed_thai_public_holidays(2026, test_db)
    assert re_inserted == 0

    holidays = database.list_holidays(test_db, year=2026)
    names = [h["name"] for h in holidays]
    assert "วันขึ้นปีใหม่" in names
    assert "วันสงกรานต์" in names
    assert "วันปิยมหาราช" in names
    assert "วันพ่อแห่งชาติ" in names

    # 2. Create custom holiday and term break
    term_break_id = database.create_holiday(
        name="ปิดภาคเรียนที่ 1/2569",
        start_date="2026-10-01",
        end_date="2026-10-31",
        holiday_type="term_break",
        enabled=1,
        db_path=test_db,
    )
    assert term_break_id > 0

    # 3. Toggle holiday
    toggled = database.toggle_holiday(term_break_id, test_db)
    assert toggled is not None
    assert toggled["enabled"] == 0

    toggled_back = database.toggle_holiday(term_break_id, test_db)
    assert toggled_back["enabled"] == 1

    # 4. Delete holiday
    deleted = database.delete_holiday(term_break_id, test_db)
    assert deleted is True
    assert database.get_holiday(term_break_id, test_db) is None


def test_check_date_suspension_modes(test_db):
    """Verify date suspension logic for normal days, holidays, term breaks, disabled holidays, and master pause."""
    database.seed_thai_public_holidays(2026, test_db)

    # 1. Normal working day
    res_normal = database.check_date_suspension("2026-06-15", test_db)
    assert res_normal["suspended"] is False
    assert res_normal["reason"] == ""

    # 2. Public holiday (Songkran: 2026-04-13 to 2026-04-15)
    res_songkran = database.check_date_suspension("2026-04-14", test_db)
    assert res_songkran["suspended"] is True
    assert "วันสงกรานต์" in res_songkran["reason"]

    # 3. Custom term break
    tb_id = database.create_holiday(
        name="ปิดเทอมฤดูร้อน",
        start_date="2026-04-01",
        end_date="2026-05-15",
        holiday_type="term_break",
        enabled=1,
        db_path=test_db,
    )
    res_tb = database.check_date_suspension("2026-04-05", test_db)
    assert res_tb["suspended"] is True
    assert "ปิดเทอม" in res_tb["reason"]

    # 4. Disabled holiday should not suspend
    database.update_holiday(tb_id, test_db, enabled=0)
    res_tb_disabled = database.check_date_suspension("2026-04-05", test_db)
    assert res_tb_disabled["suspended"] is False

    # 5. Master Pause overrides everything
    assert database.get_master_pause(test_db) is False
    database.set_master_pause(True, test_db)
    assert database.get_master_pause(test_db) is True

    res_paused = database.check_date_suspension("2026-06-15", test_db)
    assert res_paused["suspended"] is True
    assert "เปิดโหมดพักการประกาศชั่วคราว" in res_paused["reason"]

    database.set_master_pause(False, test_db)
    assert database.get_master_pause(test_db) is False


def test_scheduler_skips_when_suspended(test_db, monkeypatch):
    """Verify that Scheduler Engine safely skips scheduled announcements and keeps PA6 LOW when date is suspended."""
    import asyncio

    async def _run():
        relay = gpio_relay.get_relay()
        relay.turn_off()
        assert relay.is_on() is False

        engine = scheduler_engine.SchedulerEngine(
            db_path=test_db,
            prewarm_seconds=0.1,
            dac_wake_seconds=0.05,
            cooldown_seconds=0.05,
        )

        # Enable master pause to trigger suspension
        database.set_master_pause(True, test_db)

        now = datetime.now()
        sched = {
            "id": 999,
            "title": "ทดสอบงดประกาศวันหยุด",
            "message": "ข้อความไม่ควรเล่น",
            "scheduled_time": now.isoformat(),
            "audio_path": None,
            "audio_duration": 1.0,
            "is_enabled": 1,
        }

        # Execute job pipeline while suspended
        await engine._execute_job_pipeline(sched)

        # Verify relay was NEVER turned on
        assert relay.is_on() is False
        assert relay.read_back() == 0

        # Verify audit_logs recorded Thai suspension message
        logs = database.get_audit_logs(limit=10, db_path=test_db)
        susp_logs = [l for l in logs if "งดประกาศตามตาราง" in l["action"]]
        assert len(susp_logs) > 0
        assert "งดประกาศตามตาราง" in susp_logs[0]["details"]
        assert "ทดสอบงดประกาศวันหยุด" in susp_logs[0]["details"]

    asyncio.run(_run())


def test_instant_broadcast_allowed_during_suspension(client, test_db, monkeypatch):
    """Verify manual Instant Broadcast continues to function even during suspension/master pause."""
    # Enable master pause
    database.set_master_pause(True, test_db)

    # Manual Instant Broadcast via API should succeed despite master pause
    res = client.post("/api/broadcast/instant", json={
        "text": "ประกาศด่วนพิเศษฉุกเฉิน",
        "voice": "female",
        "speed": "1.00x",
        "use_chime": False,
        "mode": "urgent",
    })
    assert res.status_code == 200
    assert res.json()["success"] is True

    # Audit log should record urgent broadcast
    logs = database.get_audit_logs(limit=10, db_path=test_db)
    assert any("ประกาศด่วน" in l["action"] for l in logs)


def test_presets_api_endpoints(client):
    """Verify REST API endpoints for presets (GET, POST, PUT, DELETE)."""
    # 1. GET /api/presets
    res_list = client.get("/api/presets")
    assert res_list.status_code == 200
    presets = res_list.json()
    assert len(presets) >= 3

    # 2. POST /api/presets
    new_payload = {
        "title": "เสียงตามสายช่วงบ่าย",
        "text": "ข้อความทดสอบสร้างใหม่",
        "voice": "male",
        "speed": 1.0,
        "use_chime": True,
        "repeats": 1,
    }
    res_post = client.post("/api/presets", json=new_payload)
    assert res_post.status_code == 200
    created = res_post.json()
    assert "id" in created
    p_id = created["id"]
    assert created["title"] == "เสียงตามสายช่วงบ่าย"

    # 3. PUT /api/presets/{id}
    res_put = client.put(f"/api/presets/{p_id}", json={"title": "เสียงตามสายช่วงบ่าย (แก้ไข)"})
    assert res_put.status_code == 200
    assert res_put.json()["title"] == "เสียงตามสายช่วงบ่าย (แก้ไข)"

    # 4. DELETE /api/presets/{id}
    res_del = client.delete(f"/api/presets/{p_id}")
    assert res_del.status_code == 200
    assert res_del.json()["success"] is True

    # 5. DELETE 404
    assert client.delete(f"/api/presets/{p_id}").status_code == 404


def test_holidays_and_system_pause_api_endpoints(client):
    """Verify REST API endpoints for holidays and system pause."""
    # 1. GET /api/holidays
    res_h = client.get("/api/holidays")
    assert res_h.status_code == 200
    assert isinstance(res_h.json(), list)

    # 2. POST /api/holidays
    h_payload = {
        "name": "วันหยุดพิเศษประจำปี",
        "start_date": "2026-11-25",
        "end_date": "2026-11-25",
        "holiday_type": "custom",
        "enabled": True,
        "is_recurring": 1,
    }
    res_post_h = client.post("/api/holidays", json=h_payload)
    assert res_post_h.status_code == 200
    h_data = res_post_h.json()
    assert "id" in h_data
    assert h_data["is_recurring"] == 1
    h_id = h_data["id"]

    # 3. PATCH /api/holidays/{id}/recurring & /toggle
    res_rec = client.patch(f"/api/holidays/{h_id}/recurring")
    assert res_rec.status_code == 200
    assert res_rec.json()["is_recurring"] == 0

    res_rec2 = client.patch(f"/api/holidays/{h_id}/recurring")
    assert res_rec2.status_code == 200
    assert res_rec2.json()["is_recurring"] == 1

    res_toggle = client.patch(f"/api/holidays/{h_id}/toggle")
    assert res_toggle.status_code == 200
    assert res_toggle.json()["enabled"] == 0

    # 4. DELETE /api/holidays/{id}
    res_del_h = client.delete(f"/api/holidays/{h_id}")
    assert res_del_h.status_code == 200
    assert res_del_h.json()["success"] is True

    # 5. GET & POST /api/system/pause
    res_pause_get = client.get("/api/system/pause")
    assert res_pause_get.status_code == 200
    assert "paused" in res_pause_get.json()

    res_pause_post = client.post("/api/system/pause", json={"paused": True})
    assert res_pause_post.status_code == 200
    assert res_pause_post.json()["paused"] is True

    assert client.get("/api/system/pause").json()["paused"] is True

    # Revert pause
    client.post("/api/system/pause", json={"paused": False})
    assert client.get("/api/system/pause").json()["paused"] is False


def test_calendar_api_includes_suspension_and_full_details(client):
    """Verify GET /api/schedules/calendar returns events with is_suspended, suspension_reason, and all details."""
    now = datetime.now()
    tomorrow = now + timedelta(days=1)

    # Create schedule for tomorrow
    res_create = client.post("/api/schedules", json={
        "title": "ประกาศตารางปฏิทิน",
        "message": "ข้อความทดสอบปฏิทิน",
        "scheduled_time": tomorrow.replace(hour=10, minute=0, second=0).isoformat(),
        "voice": "female",
        "speed": "1.00x",
        "repeat_pattern": "daily",
    })
    assert res_create.status_code == 200

    # Add holiday covering tomorrow
    tomorrow_str = tomorrow.strftime("%Y-%m-%d")
    res_h = client.post("/api/holidays", json={
        "name": "วันหยุดทดสอบปฏิทิน",
        "start_date": tomorrow_str,
        "end_date": tomorrow_str,
        "holiday_type": "custom",
        "enabled": True,
    })
    assert res_h.status_code == 200

    # Query calendar
    res_cal = client.get(f"/api/schedules/calendar?start_date={tomorrow_str}&end_date={tomorrow_str}")
    assert res_cal.status_code == 200
    events = res_cal.json()
    assert len(events) >= 1

    ev = events[0]
    required_keys = [
        "id", "schedule_id", "title", "text", "voice", "speed",
        "use_chime", "repeats", "prewarm_time", "start_time", "end_time",
        "is_suspended", "suspension_reason"
    ]
    for k in required_keys:
        assert k in ev, f"Missing key: {k}"

    assert ev["is_suspended"] is True
    assert "วันหยุดทดสอบปฏิทิน" in ev["suspension_reason"]


def test_holidays_alias_and_toggle_api(client):
    """Verify holidays API supports aliases (title, is_active) and toggle returns both."""
    res = client.post("/api/holidays", json={
        "title": "วันสงกรานต์ทดสอบ",
        "start_date": "2026-04-13",
        "end_date": "2026-04-15",
        "holiday_type": "public",
        "is_active": True,
    })
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "วันสงกรานต์ทดสอบ"
    assert data["title"] == "วันสงกรานต์ทดสอบ"
    assert data["enabled"] == 1
    assert data["is_active"] is True
    h_id = data["id"]

    # Toggle to disabled
    res_toggle = client.patch(f"/api/holidays/{h_id}/toggle")
    assert res_toggle.status_code == 200
    t_data = res_toggle.json()
    assert t_data["enabled"] == 0
    assert t_data["is_active"] is False

    # Toggle back to enabled
    res_toggle2 = client.patch(f"/api/holidays/{h_id}/toggle")
    assert res_toggle2.status_code == 200
    t_data2 = res_toggle2.json()
    assert t_data2["enabled"] == 1
    assert t_data2["is_active"] is True

    # Cleanup
    client.delete(f"/api/holidays/{h_id}")


def test_schedule_create_and_update_aliases(client):
    """Verify schedule creation and update accept aliases (text for message, recurrence for repeat_pattern)."""
    t_time = (datetime.now() + timedelta(days=2)).replace(hour=14, minute=30, second=0).isoformat()
    res = client.post("/api/schedules", json={
        "title": "รายการทดสอบ Alias",
        "text": "ข้อความประกาศด้วยฟิลด์ text",
        "scheduled_time": t_time,
        "voice": "female",
        "speed": "1.20x",
        "recurrence": "daily",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["title"] == "รายการทดสอบ Alias"
    assert data["message"] == "ข้อความประกาศด้วยฟิลด์ text"
    s_id = data["id"]

    # PUT update using text alias
    res_put = client.put(f"/api/schedules/{s_id}", json={
        "text": "แก้ไขข้อความด้วย text",
    })
    assert res_put.status_code == 200
    updated = res_put.json()
    assert updated["message"] == "แก้ไขข้อความด้วย text"

    # Cleanup
    client.delete(f"/api/schedules/{s_id}")


def test_preset_api_flexible_types(client):
    """Verify POST and PUT /api/presets accept speed string ('1.20x'), use_chime (str/int/bool), repeats (str/int)."""
    # 1. Create with flexible types
    res_post = client.post("/api/presets", json={
        "title": "ทดสอบประเภทข้อมูลยืดหยุ่น",
        "text": "ข้อความทดสอบ",
        "voice": "female",
        "speed": "1.20x",
        "use_chime": "true",
        "repeats": "2",
    })
    assert res_post.status_code == 200, res_post.text
    preset_data = res_post.json()
    assert preset_data["speed"] == 1.2
    assert preset_data["use_chime"] == 1
    assert preset_data["repeats"] == 2
    p_id = preset_data["id"]

    # 2. Update with flexible types
    res_put = client.put(f"/api/presets/{p_id}", json={
        "speed": "0.92x",
        "use_chime": False,
        "repeats": "3",
    })
    assert res_put.status_code == 200, res_put.text
    up_data = res_put.json()
    assert up_data["speed"] == 0.92
    assert up_data["use_chime"] == 0
    assert up_data["repeats"] == 3

    # Cleanup
    client.delete(f"/api/presets/{p_id}")

