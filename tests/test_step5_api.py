import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.db.database import init_db
from app.api import main
from app.audio import tts_thai


@pytest.fixture(autouse=True)
def setup_api_test_env(tmp_path, monkeypatch):
    """Set up test environment and database for API testing."""
    test_db = tmp_path / "test_api.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


@pytest.fixture
def client():
    """Create FastAPI TestClient."""
    with TestClient(main.app) as c:
        yield c


def test_get_index_html(client):
    """Verify that root URL serves the single-page HTML dashboard."""
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Orange Pi Auto-PA" in response.text
    assert "Top Telemetry Bar" in response.text or "สถานะระบบ" in response.text


def test_get_api_status(client):
    """Verify system status API returns network, relay, RTC, and telemetry info."""
    response = client.get("/api/status")
    assert response.status_code == 200
    data = response.json()
    assert "state" in data
    assert "relay_state" in data
    assert "network" in data
    assert data["network"]["eth0"] == config.OPI_LAN_IP
    assert data["network"]["wlan0"] == config.OPI_WIFI_IP
    assert "rtc" in data
    assert "server_time" in data


def test_post_tts_preview(client):
    """Verify TTS Preview generates and returns audio/wav file for in-browser listening."""
    payload = {
        "text": "ขณะนี้เวลา 08:30 น. ทดสอบเสียงพรีวิว",
        "voice": "female",
        "speed": "0.92x",
        "use_chime": True,
        "repeats": 1,
    }
    response = client.post("/api/tts/preview", json=payload)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert len(response.content) > 10240  # Pre-flight criteria (> 10KB)


def test_post_tts_preview_male_voice_switching(client, monkeypatch):
    """Verify TTS Preview correctly forwards male voice selection without overriding to female."""
    from app.audio import tts_thai
    called_voice = []

    def mock_synthesize(text, voice="female", speed="1.20x", use_chime=True, repeats=1, **kwargs):
        called_voice.append(voice)
        dummy_file = config.AUDIO_CACHE_DIR / "dummy_preview_male.wav"
        tts_thai.generate_silence_wav(dummy_file, duration=1.0)
        return {
            "audio_path": str(dummy_file),
            "audio_duration": 1.0,
            "audio_size": dummy_file.stat().st_size,
            "audio_hash": "dummyhash",
            "audio_volume_max": -12.0,
            "engine_used": "mock-tts",
            "is_valid": True,
        }

    monkeypatch.setattr(tts_thai, "synthesize_announcement", mock_synthesize)

    # 1. Test male voice query
    payload_male = {
        "text": "ทดสอบเสียงผู้ชาย",
        "voice": "th-TH-NiwatNeural",
        "speed": "1.00x",
        "use_chime": False,
        "repeats": 1,
    }
    res_male = client.post("/api/tts/preview", json=payload_male)
    assert res_male.status_code == 200
    assert called_voice[-1] == "th-TH-NiwatNeural"

    # 2. Test male keyword alias
    client.post("/api/tts/preview", json={"text": "ทดสอบ", "voice": "male"})
    assert called_voice[-1] in ("male", "th-TH-NiwatNeural")

    # 3. Test female keyword alias
    client.post("/api/tts/preview", json={"text": "ทดสอบ", "voice": "female"})
    assert called_voice[-1] in ("female", "th-TH-PremwadeeNeural")


def test_schedules_crud_and_window_guard(client):
    """Verify schedule creation with Pre-Synthesis, Window Guard collision rejection, update, toggle, and delete."""
    now = datetime.now()
    valid_time = now + timedelta(minutes=15)

    # 1. Create valid schedule
    payload_valid = {
        "title": "เคารพธงชาติเช้า",
        "message": "ขณะนี้เวลา 08:00 น. ขอเชิญเคารพธงชาติ",
        "scheduled_time": valid_time.isoformat(),
        "voice": "female",
        "speed": "0.92x",
        "use_chime": True,
        "repeats": 1,
        "repeat_pattern": "daily",
    }
    res_create = client.post("/api/schedules", json=payload_valid)
    assert res_create.status_code == 200
    res_data = res_create.json()
    assert "id" in res_data
    sched_id = res_data["id"]
    assert res_data["is_ready"] == 1
    assert res_data["audio_duration"] > 0.5
    assert len(res_data["audio_hash"]) == 64

    # 1.1 Test offset-aware timezone datetime (+07:00) handling without TypeError
    tz_time = (now + timedelta(minutes=30)).astimezone(timezone(timedelta(hours=7)))
    payload_tz = {
        "title": "ทดสอบเวลา Timezone Offset",
        "message": "ทดสอบเวลาที่มีออฟเซ็ตเขตเวลา",
        "scheduled_time": tz_time.isoformat(),
        "voice": "female",
        "speed": "1.00x",
    }
    res_tz = client.post("/api/schedules", json=payload_tz)
    assert res_tz.status_code == 200
    assert "id" in res_tz.json()

    # 2. Chaining test: Attempt to schedule within the speech window -> successfully chains with queue_order=2 & chaining_info
    colliding_time = valid_time + timedelta(seconds=5)
    payload_collide = {
        "title": "ชนเวลา",
        "message": "ข้อความชน",
        "scheduled_time": colliding_time.isoformat(),
    }
    res_collide = client.post("/api/schedules", json=payload_collide)
    assert res_collide.status_code == 200
    collide_data = res_collide.json()
    assert collide_data["queue_order"] == 2
    assert "chaining_info" in collide_data
    assert collide_data["chaining_info"]["is_chained"] is True
    assert collide_data["chaining_info"]["queue_order"] == 2

    # 3. Read list
    res_list = client.get("/api/schedules")
    assert res_list.status_code == 200
    items = res_list.json()
    assert len(items) >= 1

    # 4. Toggle schedule
    res_toggle = client.patch(f"/api/schedules/{sched_id}/toggle")
    assert res_toggle.status_code == 200
    assert res_toggle.json()["is_enabled"] == 0

    # 5. Delete schedule
    res_del = client.delete(f"/api/schedules/{sched_id}")
    assert res_del.status_code == 200
    assert res_del.json()["success"] is True


def test_schedules_calendar_view(client):
    """Verify GET /api/schedules/calendar expands recurring and once schedules across dates."""
    # 1. Setup schedules in DB (use tomorrow to safely pass 65s window guard)
    now = datetime.now()
    tomorrow = now + timedelta(days=1)

    # Daily schedule at 08:00
    res_daily = client.post("/api/schedules", json={
        "title": "เพลงชาติ",
        "message": "แปดนาฬิกาตรง",
        "scheduled_time": tomorrow.replace(hour=8, minute=0, second=0).isoformat(),
        "repeat_pattern": "daily",
    })
    assert res_daily.status_code == 200

    # Weekdays schedule at 12:00
    res_wk = client.post("/api/schedules", json={
        "title": "พักเที่ยง",
        "message": "สิบสองนาฬิกา พักรับประทานอาหาร",
        "scheduled_time": tomorrow.replace(hour=12, minute=0, second=0).isoformat(),
        "repeat_pattern": "weekdays",
    })
    assert res_wk.status_code == 200

    # Once schedule on Friday 2026-11-20
    res_once = client.post("/api/schedules", json={
        "title": "กิจกรรมพิเศษ",
        "message": "กิจกรรมวันศุกร์",
        "scheduled_time": tomorrow.replace(hour=15, minute=30, second=0).isoformat(),
        "repeat_pattern": "once",
        "specific_date": "2026-11-20",
    })
    assert res_once.status_code == 200

    # Call calendar endpoint from Monday 2026-11-16 to Sunday 2026-11-22 (7 days)
    res = client.get("/api/schedules/calendar?start_date=2026-11-16&end_date=2026-11-22")
    assert res.status_code == 200
    events = res.json()
    assert isinstance(events, list)

    # Daily schedule produces 7 occurrences
    daily_events = [e for e in events if e["title"] == "เพลงชาติ"]
    assert len(daily_events) == 7

    # Weekdays schedule produces 5 occurrences (Mon-Fri)
    weekday_events = [e for e in events if e["title"] == "พักเที่ยง"]
    assert len(weekday_events) == 5

    # Once schedule produces exactly 1 occurrence on 2026-11-20
    once_events = [e for e in events if e["title"] == "กิจกรรมพิเศษ"]
    assert len(once_events) == 1
    assert once_events[0]["date"] == "2026-11-20"

    # Verify event structure
    first = events[0]
    for key in ("id", "schedule_id", "title", "date", "prewarm_time", "start_time", "end_time", "duration_sec", "voice", "speed", "repeats", "enabled"):
        assert key in first
        assert first[key] is not None


def test_emergency_stop_and_logs(client):
    """Verify emergency stop endpoint halts system and logs the event."""
    # Emergency Stop
    res_stop = client.post("/api/emergency-stop")
    assert res_stop.status_code == 200
    assert res_stop.json()["success"] is True

    # Audit Logs
    res_logs = client.get("/api/logs")
    assert res_logs.status_code == 200
    logs = res_logs.json()
    assert len(logs) > 0
    assert any("EMERGENCY_STOP" in l["action"] for l in logs)

    # Test single log deletion: DELETE /api/logs/{log_id}
    target_log_id = logs[0]["id"]
    res_del = client.delete(f"/api/logs/{target_log_id}")
    assert res_del.status_code == 200
    assert res_del.json()["status"] == "deleted"
    assert res_del.json()["log_id"] == target_log_id

    # Test non-existent log deletion returns 404
    res_del_404 = client.delete("/api/logs/99999999")
    assert res_del_404.status_code == 404


def test_manual_relay_and_time_sync(client):
    """Verify manual relay toggle and time sync API endpoints."""
    # Manual Relay ON
    res_relay_on = client.post("/api/relay/manual", json={"state": True})
    assert res_relay_on.status_code == 200
    assert res_relay_on.json()["relay_state"] == "ON"

    # Manual Relay OFF
    res_relay_off = client.post("/api/relay/manual", json={"state": False})
    assert res_relay_off.status_code == 200
    assert res_relay_off.json()["relay_state"] == "OFF"

    # Time Sync
    client_ts = datetime.now().isoformat()
    res_sync = client.post("/api/time/sync", json={"client_timestamp": client_ts})
    assert res_sync.status_code == 200
    sync_data = res_sync.json()
    assert "server_time" in sync_data
    assert "diff_seconds" in sync_data


def test_instant_broadcast_default_safe_standard_and_logs_retention(client):
    """Verify instant broadcast operates with default safe standard and logs filter within 30 days in Thai."""
    from app.db import database

    # 1. Trigger instant broadcast without specifying mode
    payload = {
        "text": "ข้อความประกาศด่วนมาตรฐาน",
        "voice": "female",
    }
    res_instant = client.post("/api/broadcast/instant", json=payload)
    assert res_instant.status_code == 200
    data = res_instant.json()
    assert data["success"] is True
    assert data["mode"] == "standard"

    # 2. Insert old log (40 days ago) directly to test 30-day retention filtering
    conn = database.get_db_connection()
    cursor = conn.cursor()
    old_ts = (datetime.now() - timedelta(days=40)).isoformat()
    cursor.execute(
        "INSERT INTO audit_logs (timestamp, actor, action, target, status, details) VALUES (?, ?, ?, ?, ?, ?)",
        (old_ts, "test_admin", "OLD_LOG_RECORD", "SYSTEM", "SUCCESS", "บันทึกเก่าเกิน 30 วัน"),
    )
    conn.commit()
    conn.close()

    # 3. GET /api/logs should only return logs from the last 30 days
    res_logs = client.get("/api/logs?days=30")
    assert res_logs.status_code == 200
    logs = res_logs.json()
    assert len(logs) > 0
    # Old log must NOT be present
    assert not any(l["action"] == "OLD_LOG_RECORD" for l in logs)
    # Instant broadcast log must be present and contain Thai text
    assert any("ประกาศด่วน" in l["action"] for l in logs)


def test_tts_failure_returns_503(client, monkeypatch):
    """Verify that when TTS synthesis fails, API endpoints return HTTP 503 with Thai error detail."""
    from app.audio import tts_thai

    def mock_fail(*args, **kwargs):
        raise RuntimeError("ไม่สามารถสังเคราะห์เสียงพูดได้ กรุณาตรวจสอบการเชื่อมต่ออินเทอร์เน็ต")

    monkeypatch.setattr(tts_thai, "synthesize_announcement", mock_fail)

    res = client.post("/api/tts/preview", json={"text": "ทดสอบล้มเหลว"})
    assert res.status_code == 503
    assert "ไม่สามารถสังเคราะห์เสียงพูดได้" in res.json()["detail"]

    res_instant = client.post("/api/broadcast/instant", json={"text": "ทดสอบล้มเหลว"})
    assert res_instant.status_code == 503
    assert "ไม่สามารถสังเคราะห์เสียงพูดได้" in res_instant.json()["detail"]


def test_get_favicon(client):
    """Verify GET /favicon.ico returns 204 No Content."""
    res = client.get("/favicon.ico")
    assert res.status_code == 204


def test_bulk_delete_audit_logs(client):
    """Verify POST /api/logs/bulk-delete deletes multiple audit logs by ID."""
    database.log_audit("tester", "TEST_BULK_1", "target_1", "SUCCESS", "Bulk item 1")
    database.log_audit("tester", "TEST_BULK_2", "target_2", "SUCCESS", "Bulk item 2")
    database.log_audit("tester", "TEST_BULK_3", "target_3", "SUCCESS", "Bulk item 3")

    logs = database.get_audit_logs(limit=20)
    target_logs = [l for l in logs if l["action"] in ("TEST_BULK_1", "TEST_BULK_2", "TEST_BULK_3")]
    assert len(target_logs) >= 3

    id1 = [l["id"] for l in target_logs if l["action"] == "TEST_BULK_1"][0]
    id2 = [l["id"] for l in target_logs if l["action"] == "TEST_BULK_2"][0]
    id3 = [l["id"] for l in target_logs if l["action"] == "TEST_BULK_3"][0]

    # Delete id1 and id2
    res = client.post("/api/logs/bulk-delete", json={"ids": [id1, id2]})
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["deleted_count"] == 2

    # Verify id1 and id2 are removed, while id3 still exists
    remaining = database.get_audit_logs(limit=30)
    remaining_ids = [l["id"] for l in remaining]
    assert id1 not in remaining_ids
    assert id2 not in remaining_ids
    assert id3 in remaining_ids

    # Empty bulk delete returns 0
    res_empty = client.post("/api/logs/bulk-delete", json={"ids": []})
    assert res_empty.status_code == 200
    assert res_empty.json()["deleted_count"] == 0


def test_schedule_create_repeating_past_time_succeeds(client):
    """POST /api/schedules with repeating pattern whose time today has passed should succeed (auto-advance to tomorrow)."""
    now = datetime.now()
    past_time_today = (now - timedelta(hours=2)).replace(second=0, microsecond=0).isoformat()
    res = client.post("/api/schedules", json={
        "title": "ทดสอบทำซ้ำเวลาที่ผ่านไปแล้ว",
        "message": "ข้อความทดสอบรอบถัดไป",
        "scheduled_time": past_time_today,
        "voice": "female",
        "speed": "1.20x",
        "repeat_pattern": "daily",
    })
    assert res.status_code == 200
    sched_id = res.json()["id"]

    # Cleanup
    client.delete(f"/api/schedules/{sched_id}")


def test_schedule_create_overlapping_assigns_queue_order_and_chaining_info(client):
    """POST /api/schedules with overlapping time should lift 409, assign queue_order and return chaining_info."""
    now = datetime.now()
    t1_dt = (now + timedelta(hours=4)).replace(second=0, microsecond=0)
    t1 = t1_dt.isoformat()
    res1 = client.post("/api/schedules", json={
        "title": "รายการเดิม",
        "message": "ข้อความรายการเดิม",
        "scheduled_time": t1,
        "voice": "female",
        "speed": "1.20x",
        "repeat_pattern": "daily",
    })
    assert res1.status_code == 200
    id1 = res1.json()["id"]
    assert res1.json().get("queue_order") == 1

    # Attempt to create colliding schedule within speech window (t1 + 15 seconds)
    t2_dt = t1_dt + timedelta(seconds=15)
    t2 = t2_dt.isoformat()
    res2 = client.post("/api/schedules", json={
        "title": "รายการใหม่ที่ทับซ้อน",
        "message": "ข้อความรายการทับซ้อน",
        "scheduled_time": t2,
        "voice": "female",
        "speed": "1.20x",
        "repeat_pattern": "daily",
    })
    assert res2.status_code == 200
    data2 = res2.json()
    id2 = data2["id"]
    assert data2["queue_order"] == 2
    assert "chaining_info" in data2
    ci = data2["chaining_info"]
    assert ci["is_chained"] is True
    assert ci["queue_order"] == 2
    assert ci["chained_after_title"] == "รายการเดิม"
    assert "estimated_actual_start_time" in ci
    assert ci["total_chain_duration_sec"] > 0

    # Cleanup
    client.delete(f"/api/schedules/{id1}")
    client.delete(f"/api/schedules/{id2}")


def test_api_endpoints_support_use_outro(client, monkeypatch):
    """Verify use_outro parameter across /api/tts/preview, /api/schedules, /api/broadcast/instant, and /api/presets."""
    from app.audio import tts_thai
    captured_kwargs = []

    orig_synth = tts_thai.synthesize_announcement
    def mock_synth(*args, **kwargs):
        captured_kwargs.append(kwargs)
        dummy_file = config.AUDIO_CACHE_DIR / "dummy_outro_test.wav"
        tts_thai.generate_silence_wav(dummy_file, duration=1.0)
        return {
            "audio_path": str(dummy_file),
            "audio_duration": 1.0,
            "audio_size": dummy_file.stat().st_size,
            "audio_hash": "dummyoutrohash",
            "audio_volume_max": -12.0,
            "engine_used": "mock-tts",
            "is_valid": True,
        }

    monkeypatch.setattr(tts_thai, "synthesize_announcement", mock_synth)

    # 1. Preview with use_outro=False
    res_preview = client.post("/api/tts/preview", json={
        "text": "ทดสอบเสียงปิดท้าย",
        "use_outro": False,
    })
    assert res_preview.status_code == 200
    assert captured_kwargs[-1].get("use_outro") is False

    # 2. Schedules CRUD with use_outro
    now = datetime.now()
    future_time = (now + timedelta(minutes=25)).isoformat()
    res_create = client.post("/api/schedules", json={
        "title": "ทดสอบ Outro Schedule",
        "message": "ทดสอบเสียงกริ่งปิดท้าย",
        "scheduled_time": future_time,
        "use_outro": False,
        "repeat_pattern": "daily",
    })
    assert res_create.status_code == 200
    sched_data = res_create.json()
    assert sched_data["use_outro"] == 0
    assert captured_kwargs[-1].get("use_outro") is False

    # Update use_outro to True
    res_up = client.put(f"/api/schedules/{sched_data['id']}", json={"use_outro": True})
    assert res_up.status_code == 200
    assert res_up.json()["use_outro"] == 1
    assert captured_kwargs[-1].get("use_outro") is True

    # 3. Instant Broadcast with use_outro
    res_instant = client.post("/api/broadcast/instant", json={
        "text": "ประกาศด่วนปิดท้าย",
        "use_outro": False,
    })
    assert res_instant.status_code == 200
    assert captured_kwargs[-1].get("use_outro") is False

    # 4. Presets CRUD with use_outro
    res_preset = client.post("/api/presets", json={
        "title": "พรีเซ็ตปิดท้าย",
        "text": "ข้อความพรีเซ็ต",
        "use_outro": False,
    })
    assert res_preset.status_code == 200
    p_data = res_preset.json()
    assert p_data["use_outro"] == 0

    res_preset_up = client.put(f"/api/presets/{p_data['id']}", json={"use_outro": True})
    assert res_preset_up.status_code == 200
    assert res_preset_up.json()["use_outro"] == 1

    # Cleanup
    client.delete(f"/api/schedules/{sched_data['id']}")
    client.delete(f"/api/presets/{p_data['id']}")


def test_sequential_chime_chaining_and_outro(client, monkeypatch):
    """Verify Sequential Chaining Chime Rules:
    - Queue 1 (first in cluster): use_chime=True, use_outro=False, chime_rounds=1
    - Queue 2..N-1 (middle in cluster): use_chime=False, use_outro=False, chime_rounds=0
    - Queue N (last in cluster): use_chime=False, use_outro=True, chime_rounds=0
    - Standalone (single): use_chime=True, use_outro=True
    - Dynamic re-sync on delete and toggle
    """
    dummy_wav = config.AUDIO_CACHE_DIR / "dummy_chain_test.wav"
    tts_thai.generate_silence_wav(dummy_wav, duration=3.0)

    captured_syntheses = []

    def mock_synth(text, voice="female", speed="1.00x", use_chime=True, repeats=1, use_outro=True, **kwargs):
        captured_syntheses.append({
            "text": text,
            "use_chime": use_chime,
            "repeats": repeats,
            "use_outro": use_outro,
        })
        return {
            "audio_path": str(dummy_wav),
            "audio_duration": 4.5,
            "audio_size": 10000,
            "audio_hash": f"hash_{len(captured_syntheses)}_{int(use_chime)}_{int(use_outro)}",
            "engine_used": "mock",
            "is_valid": True,
        }

    monkeypatch.setattr(tts_thai, "synthesize_announcement", mock_synth)

    target_time = (datetime.now() + timedelta(hours=3)).replace(second=0, microsecond=0).isoformat()

    # 1. Create first schedule in cluster (A) -> Standalone initially
    res_a = client.post("/api/schedules", json={
        "title": "Chain A",
        "message": "ข้อความ A",
        "scheduled_time": target_time,
        "use_chime": True,
        "use_outro": True,
        "repeat_pattern": "daily",
    })
    assert res_a.status_code == 200
    id_a = res_a.json()["id"]

    # 2. Create second schedule in cluster (B) -> Now cluster size 2 (A=first, B=last)
    res_b = client.post("/api/schedules", json={
        "title": "Chain B",
        "message": "ข้อความ B",
        "scheduled_time": target_time,
        "use_chime": True,
        "use_outro": True,
        "repeat_pattern": "daily",
    })
    assert res_b.status_code == 200
    id_b = res_b.json()["id"]

    # 3. Create third schedule in cluster (C) -> Cluster size 3 (A=first, B=middle, C=last)
    res_c = client.post("/api/schedules", json={
        "title": "Chain C",
        "message": "ข้อความ C",
        "scheduled_time": target_time,
        "use_chime": True,
        "use_outro": True,
        "repeat_pattern": "daily",
    })
    assert res_c.status_code == 200
    id_c = res_c.json()["id"]

    # Verify database state for A, B, C
    sched_a = client.get("/api/schedules").json()
    sched_map = {s["id"]: s for s in sched_a}

    assert sched_map[id_a]["queue_order"] == 1
    assert sched_map[id_a]["chime_rounds"] == 1
    assert sched_map[id_a]["use_outro"] == 0  # Queue 1: Intro chime ONLY

    assert sched_map[id_b]["queue_order"] == 2
    assert sched_map[id_b]["chime_rounds"] == 0  # Queue 2: NO chime
    assert sched_map[id_b]["use_outro"] == 0

    assert sched_map[id_c]["queue_order"] == 3
    assert sched_map[id_c]["chime_rounds"] == 0  # Queue 3: Outro chime ONLY
    assert sched_map[id_c]["use_outro"] == 1

    # 4. Delete middle schedule (B) -> Remaining: A (first), C (now last, order 2)
    res_del_b = client.delete(f"/api/schedules/{id_b}")
    assert res_del_b.status_code == 200

    sched_map = {s["id"]: s for s in client.get("/api/schedules").json()}
    assert sched_map[id_a]["queue_order"] == 1
    assert sched_map[id_a]["chime_rounds"] == 1
    assert sched_map[id_a]["use_outro"] == 0

    assert sched_map[id_c]["queue_order"] == 2
    assert sched_map[id_c]["chime_rounds"] == 0
    assert sched_map[id_c]["use_outro"] == 1

    # 5. Toggle C off -> Remaining active: A (now standalone)
    res_toggle_c = client.patch(f"/api/schedules/{id_c}/toggle")
    assert res_toggle_c.status_code == 200

    sched_map = {s["id"]: s for s in client.get("/api/schedules").json()}
    assert sched_map[id_a]["queue_order"] == 1
    assert sched_map[id_a]["chime_rounds"] == 1
    assert sched_map[id_a]["use_outro"] == 1  # Standalone: has both intro and outro!

    # Cleanup
    client.delete(f"/api/schedules/{id_a}")
    client.delete(f"/api/schedules/{id_c}")


