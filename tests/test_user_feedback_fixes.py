import os
from pathlib import Path
import sqlite3
import pytest
from datetime import datetime, timedelta

from app.db import database

def test_database_presets_schema_and_toggle(tmp_path):
    db_file = tmp_path / "test_db.sqlite"
    database.init_db(db_file)
    
    # Create preset with new retention & enable fields
    p_id = database.create_preset(
        title="ข้อความทดสอบ",
        text="สวัสดีตอนเช้า",
        is_enabled=1,
        retention_label="1_week",
        expires_at="2026-12-01T00:00:00",
        db_path=db_file,
    )
    p = database.get_preset(p_id, db_path=db_file)
    assert p is not None
    assert p["is_enabled"] == 1
    assert p["retention_label"] == "1_week"
    assert p["expires_at"] == "2026-12-01T00:00:00"

    # Toggle preset status (1 -> 0)
    toggled = database.toggle_preset(p_id, db_path=db_file)
    assert toggled is not None
    assert toggled["is_enabled"] == 0

    # Toggle preset status again (0 -> 1)
    toggled2 = database.toggle_preset(p_id, db_path=db_file)
    assert toggled2 is not None
    assert toggled2["is_enabled"] == 1

def test_database_schedule_update_message_and_clear_preset(tmp_path):
    db_file = tmp_path / "test_db.sqlite"
    database.init_db(db_file)
    
    s_id = database.create_schedule(
        title="ตารางที่ 1",
        message="ข้อความเดิม",
        scheduled_time="2026-12-01T08:00:00",
        preset_id=10,
        auto_disable_weekly=1,
        db_path=db_file,
    )
    s = database.get_schedule(s_id, db_path=db_file)
    assert s is not None
    assert s["message"] == "ข้อความเดิม"
    assert s["preset_id"] == 10
    assert s["auto_disable_weekly"] == 1

    # Update message and clear preset_id
    success = database.update_schedule(
        s_id,
        message="ข้อความที่แก้ไขใหม่",
        preset_id=None,
        auto_disable_weekly=0,
        db_path=db_file,
    )
    assert success is True

    updated = database.get_schedule(s_id, db_path=db_file)
    assert updated["message"] == "ข้อความที่แก้ไขใหม่"
    assert updated["preset_id"] is None
    assert updated["auto_disable_weekly"] == 0


def test_database_cleanup_expired_presets(tmp_path):
    db_file = tmp_path / 'test_db.sqlite'
    database.init_db(db_file)
    audio_file = tmp_path / 'temp_audio.wav'
    audio_file.write_text('dummy')

    p1 = database.create_preset(
        title='Active Preset',
        text='test',
        expires_at='2099-01-01T00:00:00',
        db_path=db_file,
    )
    p2 = database.create_preset(
        title='Expired Preset',
        text='test',
        audio_path=str(audio_file),
        expires_at='2020-01-01T00:00:00',
        db_path=db_file,
    )
    deleted = database.cleanup_expired_presets('2025-01-01T00:00:00', db_path=db_file)
    assert p2 in deleted
    assert not audio_file.exists()
    assert database.get_preset(p2, db_path=db_file) is None
    assert database.get_preset(p1, db_path=db_file) is not None


from fastapi.testclient import TestClient
from app.api.main import app

@pytest.fixture
def client():
    return TestClient(app)

def test_toggle_preset_endpoint(client):
    # Fetch first preset or create one
    presets_res = client.get('/api/presets')
    presets = presets_res.json()
    assert len(presets) > 0
    p_id = presets[0]['id']
    initial_enabled = presets[0].get('is_enabled', 1)

    # Toggle
    res = client.patch(f'/api/presets/{p_id}/toggle')
    assert res.status_code == 200
    data = res.json()
    assert data['is_enabled'] == (0 if initial_enabled == 1 else 1)

    # Toggle back
    res2 = client.patch(f'/api/presets/{p_id}/toggle')
    assert res2.status_code == 200
    assert res2.json()['is_enabled'] == initial_enabled

def test_instant_broadcast_retention_presets_only(client):
    init_scheds = client.get('/api/schedules').json()
    init_presets = client.get('/api/presets').json()

    res = client.post('/api/broadcast/instant', json={
        'text': 'ข้อความทดสอบประกาศครั้งเดียวบันทึก 1 สัปดาห์',
        'retention': '1_week',
        'voice': 'female',
        'speed': '1.00x',
        'mode': 'urgent',
        'prewarm_seconds': 0.0,
    })
    assert res.status_code == 200
    assert res.json()['success'] is True

    # Schedules count must NOT change
    after_scheds = client.get('/api/schedules').json()
    assert len(after_scheds) == len(init_scheds), 'Must NOT create schedule in calendar!'

    # Presets count must increase by 1
    after_presets = client.get('/api/presets').json()
    assert len(after_presets) == len(init_presets) + 1
    new_preset = after_presets[-1]
    assert new_preset['retention_label'] == '1_week'
    assert new_preset['expires_at'] is not None

def test_broadcast_test_pa_endpoint(client):
    res = client.post('/api/broadcast/test-pa', json={
        'text': 'ทดสอบเสียงตามสาย PA',
        'voice': 'female',
        'speed': '1.00x',
        'use_chime': True,
        'repeats': 1,
        'use_outro': False,
    })
    assert res.status_code == 200
    data = res.json()
    assert data['success'] is True
    assert 'audio_duration' in data

def test_update_schedule_api_persists_message_and_clears_preset(client):
    # 1. Create a schedule (one-off dates must be in the future)
    future_day = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d')
    create_res = client.post('/api/schedules', json={
        'title': 'ตารางก่อนแก้',
        'message': 'ข้อความก่อนแก้',
        'scheduled_time': f'{future_day}T09:30:00',
        'repeat_pattern': 'once',
        'specific_date': future_day,
        'preset_id': 1,
        'auto_disable_weekly': 1
    })
    assert create_res.status_code == 200
    created = create_res.json()
    s_id = created['id']
    assert created['preset_id'] == 1
    assert created['message'] == 'ข้อความก่อนแก้'

    # 2. Update with new message and preset_id = None
    update_res = client.put(f'/api/schedules/{s_id}', json={
        'title': 'ตารางหลังแก้',
        'message': 'ข้อความใหม่ที่แก้ไขสำเร็จ',
        'preset_id': None,
        'auto_disable_weekly': 0
    })
    assert update_res.status_code == 200
    updated = update_res.json()
    assert updated['title'] == 'ตารางหลังแก้'
    assert updated['message'] == 'ข้อความใหม่ที่แก้ไขสำเร็จ'
    assert updated['preset_id'] is None
    assert updated['auto_disable_weekly'] == 0


from app.scheduler.scheduler_engine import SchedulerEngine
from app.hardware import gpio_relay

def test_scheduler_skips_disabled_preset(tmp_path):
    db_file = tmp_path / 'test_scheduler.sqlite'
    database.init_db(db_file)
    engine = SchedulerEngine(db_path=db_file)

    p_id = database.create_preset(
        title='ปิดใช้งานอยู่',
        text='ข้อความที่ปิดใช้งาน',
        is_enabled=0,
        db_path=db_file,
    )
    s_id = database.create_schedule(
        title='ตารางผูกพรีเซ็ตปิดใช้งาน',
        message='ข้อความ',
        scheduled_time='2026-12-01T08:00:00',
        repeat_pattern='daily',
        preset_id=p_id,
        is_enabled=1,
        skip_guard=True,
        db_path=db_file,
    )
    
    sim_time = datetime(2026, 12, 1, 8, 0, 0)
    import asyncio
    triggered = asyncio.run(engine.check_schedules_tick(simulated_now=sim_time))
    # Must NOT trigger because preset is disabled
    assert len(triggered) == 0

def test_scheduler_auto_disables_weekly_schedule(tmp_path):
    db_file = tmp_path / 'test_scheduler_weekly.sqlite'
    database.init_db(db_file)
    engine = SchedulerEngine(db_path=db_file)

    # Schedule created 8 days ago with auto_disable_weekly=1
    eight_days_ago = (datetime.now() - timedelta(days=8)).isoformat()
    s_id = database.create_schedule(
        title='ตารางครบ 1 สัปดาห์',
        message='ข้อความหมดอายุ',
        scheduled_time='2026-12-01T08:00:00',
        repeat_pattern='daily',
        auto_disable_weekly=1,
        is_enabled=1,
        skip_guard=True,
        db_path=db_file,
    )
    # Manually update created_at to 8 days ago in db
    conn = database.get_db_connection(db_file)
    conn.cursor().execute('UPDATE schedules SET created_at = ? WHERE id = ?', (eight_days_ago, s_id))
    conn.commit()
    conn.close()

    sim_time = datetime.now().replace(hour=8, minute=0, second=0, microsecond=0)
    import asyncio
    asyncio.run(engine.check_schedules_tick(simulated_now=sim_time))

    # Must be auto-disabled
    sched = database.get_schedule(s_id, db_path=db_file)
    assert sched['is_enabled'] == 0
