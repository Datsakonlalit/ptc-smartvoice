import os
import sys
import pytest
from datetime import datetime, timedelta, timezone

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db.database import (
    init_db,
    get_db_connection,
    check_schedule_window_guard,
    create_schedule,
    get_schedule,
    update_schedule,
    delete_schedule,
    list_schedules,
    log_audit,
    get_audit_logs,
    cleanup_old_logs,
    get_system_state,
    set_system_state,
)


@pytest.fixture(autouse=True)
def setup_test_db(tmp_path, monkeypatch):
    """Set up an isolated test database for each test run."""
    test_db = tmp_path / "test_pa_schedule.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


def test_config_constants():
    """Verify that config contains all required architecture constants."""
    assert config.GPIO_PIN_NAME == "PA20"
    assert config.GPIO_PHYSICAL_PIN == 37
    assert config.GPIO_CHIP == "gpiochip0"
    assert config.GPIO_LINE_OFFSET == 20

    assert config.PREWARM_SECONDS == 60
    assert config.DAC_WAKE_SECONDS == 5
    assert config.COOLDOWN_SECONDS == 60
    assert config.RELAY_HOLD_GAP_SECONDS == 300
    assert config.MAX_RELAY_ON_SECONDS == 600

    assert config.HOST == "0.0.0.0"
    assert config.PORT == 8000
    assert config.OPI_WIFI_IP == "192.168.100.254"
    assert config.OPI_LAN_IP == "10.0.10.254"

    if sys.platform.startswith("win"):
        assert config.SIMULATION is True
    else:
        assert config.SIMULATION is False


def test_sqlite_wal_mode(setup_test_db):
    """Verify that SQLite database runs in WAL mode with NORMAL synchrony."""
    test_db = setup_test_db
    conn = get_db_connection(test_db)
    cursor = conn.cursor()

    cursor.execute("PRAGMA journal_mode;")
    mode = cursor.fetchone()[0]
    assert mode.lower() == "wal", f"Expected WAL mode, got {mode}"

    cursor.execute("PRAGMA synchronous;")
    sync = cursor.fetchone()[0]
    # 1 corresponds to NORMAL in SQLite
    assert sync == 1 or str(sync).upper() == "NORMAL", f"Expected synchronous=NORMAL, got {sync}"

    conn.close()


def test_schedule_crud(setup_test_db):
    """Verify CRUD operations on schedules table."""
    now = datetime.now()
    future_time = now + timedelta(minutes=10)

    # 1. Create
    sched_id = create_schedule(
        title="ประกาศเคารพธงชาติ",
        message="ขอเชิญทุกท่านร่วมร้องเพลงชาติไทย",
        scheduled_time=future_time,
        audio_duration=30.0,
        repeat_pattern="daily",
        speaker_gender="female",
    )
    assert sched_id > 0

    # 2. Read
    item = get_schedule(sched_id)
    assert item is not None
    assert item["title"] == "ประกาศเคารพธงชาติ"
    assert item["audio_duration"] == 30.0
    assert item["is_enabled"] == 1

    # 3. Update
    update_schedule(
        sched_id,
        title="ประกาศเคารพธงชาติตอนเช้า",
        audio_duration=35.0,
        is_ready=1,
    )
    updated = get_schedule(sched_id)
    assert updated["title"] == "ประกาศเคารพธงชาติตอนเช้า"
    assert updated["audio_duration"] == 35.0
    assert updated["is_ready"] == 1

    # 4. List
    all_items = list_schedules()
    assert len(all_items) == 1

    # 5. Delete
    delete_schedule(sched_id)
    assert get_schedule(sched_id) is None
    assert len(list_schedules()) == 0


def test_audit_logs_and_system_state(setup_test_db):
    """Verify audit logging and key-value system state store."""
    # Audit log
    log_audit(
        actor="admin",
        action="CREATE_SCHEDULE",
        target="schedule_1",
        status="SUCCESS",
        details="Created national anthem schedule",
    )
    logs = get_audit_logs()
    assert len(logs) == 1
    assert logs[0]["actor"] == "admin"
    assert logs[0]["action"] == "CREATE_SCHEDULE"

    # System state
    set_system_state("relay_status", "STANDBY")
    state_val = get_system_state("relay_status")
    assert state_val == "STANDBY"

    set_system_state("relay_status", "PRE_WARMING")
    assert get_system_state("relay_status") == "PRE_WARMING"


def test_audit_logs_retention_and_cleanup(setup_test_db):
    """Verify 30-day retention filtering and cleanup_old_logs automatic purge."""
    test_db = setup_test_db
    conn = get_db_connection(test_db)
    cursor = conn.cursor()

    # 1. Insert an old log (35 days ago) and a recent log (5 days ago)
    old_ts = (datetime.now() - timedelta(days=35)).isoformat()
    recent_ts = (datetime.now() - timedelta(days=5)).isoformat()

    cursor.execute(
        "INSERT INTO audit_logs (timestamp, actor, action, target, status, details) VALUES (?, ?, ?, ?, ?, ?)",
        (old_ts, "system", "OLD_EVENT", "system", "SUCCESS", "บันทึกเก่าเกิน 30 วัน"),
    )
    cursor.execute(
        "INSERT INTO audit_logs (timestamp, actor, action, target, status, details) VALUES (?, ?, ?, ?, ?, ?)",
        (recent_ts, "operator", "RECENT_EVENT", "system", "SUCCESS", "บันทึกภายใน 30 วัน"),
    )
    conn.commit()
    conn.close()

    # 2. get_audit_logs(days=30) should return only the recent log
    logs_30d = get_audit_logs(days=30, db_path=test_db)
    assert len(logs_30d) == 1
    assert logs_30d[0]["action"] == "RECENT_EVENT"

    # 3. Call cleanup_old_logs(days=30)
    purged = cleanup_old_logs(days=30, db_path=test_db)
    assert purged == 1

    # 4. Total count in DB should now be 1 (the recent event only)
    conn = get_db_connection(test_db)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM audit_logs")
    count = cursor.fetchone()[0]
    conn.close()
    assert count == 1


def test_schedule_window_guard_minimum_notice(setup_test_db):
    """Schedule Window Guard should reject once schedules created with less than 65 seconds notice."""
    now = datetime.now()
    too_close = now + timedelta(seconds=40)

    # Less than 65s notice must raise ValueError with clean Thai message
    with pytest.raises(ValueError, match="ไม่สามารถตั้งเวลาประกาศย้อนหลังได้ กรุณาเลือกเวลาล่วงหน้าอย่างน้อย 2 นาที"):
        check_schedule_window_guard(
            scheduled_time=too_close,
            audio_duration=20.0,
            repeat_pattern="once",
        )


def test_schedule_window_guard_repeating_past_time_autoshifts(setup_test_db):
    """Repeating schedules whose time of day has already passed today should auto-advance to tomorrow without error."""
    now = datetime.now()
    # 2 hours in the past of today
    past_time_today = (now - timedelta(hours=2)).replace(second=0, microsecond=0)

    # Should NOT raise ValueError; auto-shifts to tomorrow
    res = check_schedule_window_guard(
        scheduled_time=past_time_today,
        audio_duration=30.0,
        repeat_pattern="daily",
    )
    assert res is True


def test_schedule_window_guard_conflict_error_attributes(setup_test_db):
    """Reservation collision must raise ScheduleConflictError containing conflict_title, conflict_time, and suggested_time."""
    from app.db.database import ScheduleConflictError
    now = datetime.now()
    sched1_time = now + timedelta(minutes=20)
    create_schedule(
        title="เพลงชาติ",
        message="เคารพธงชาติ",
        scheduled_time=sched1_time,
        audio_duration=60.0,
        repeat_pattern="daily",
    )

    # Colliding attempt inside reservation window
    colliding_time = sched1_time + timedelta(seconds=15)
    with pytest.raises(ScheduleConflictError) as exc_info:
        check_schedule_window_guard(
            scheduled_time=colliding_time,
            audio_duration=30.0,
            repeat_pattern="daily",
        )

    err = exc_info.value
    assert err.conflict_title == "เพลงชาติ"
    assert err.conflict_time == sched1_time.strftime("%H:%M")
    assert err.suggested_time is not None
    assert ":" in err.suggested_time
    assert err.suggested_time != sched1_time.strftime("%H:%M")


def test_schedule_window_guard_overlap_prevention(setup_test_db):
    """Schedule Window Guard must detect and prevent speaker reservation window collisions."""
    now = datetime.now()
    # Schedule 1: Starts at T+10 min, duration 30s
    # Reservation 1: [T+9 min (-60s)] to [T+10 min + 30s + 10s cooldown = T+10m40s]
    sched1_time = now + timedelta(minutes=10)
    create_schedule(
        title="Job 1",
        message="ข้อความที่ 1",
        scheduled_time=sched1_time,
        audio_duration=30.0,
    )

    # Test 1: Colliding schedule inside reservation window
    # Attempting to start at T+10m15s (within Job 1 playback)
    colliding_time_1 = sched1_time + timedelta(seconds=15)
    with pytest.raises(ValueError, match="เวลาทับซ้อน"):
        check_schedule_window_guard(
            scheduled_time=colliding_time_1,
            audio_duration=20.0,
        )

    # Test 2: Colliding schedule whose pre-warm (T-60s) overlaps with Job 1 cooldown
    # Job 1 ends reservation at sched1_time + 40s
    # If Job 2 starts at sched1_time + 70s, its pre-warm starts at sched1_time + 10s (overlap!)
    colliding_time_2 = sched1_time + timedelta(seconds=70)
    with pytest.raises(ValueError, match="เวลาทับซ้อน"):
        check_schedule_window_guard(
            scheduled_time=colliding_time_2,
            audio_duration=20.0,
        )

    # Test 3: Safe schedule with sufficient gap
    # Safe start: sched1_time + 120s (pre-warm starts at +60s, which is after +40s cooldown)
    safe_time = sched1_time + timedelta(minutes=5)
    # Should not raise exception
    check_schedule_window_guard(
        scheduled_time=safe_time,
        audio_duration=25.0,
    )


def test_schedule_window_guard_exclude_self_on_update(setup_test_db):
    """When updating an existing schedule, its own window should not collide with itself."""
    now = datetime.now()
    sched_time = now + timedelta(minutes=15)

    sched_id = create_schedule(
        title="Self Collision Test",
        message="ทดสอบการอัปเดต",
        scheduled_time=sched_time,
        audio_duration=30.0,
    )

    # Updating with same time and exclude_id=sched_id must succeed
    check_schedule_window_guard(
        scheduled_time=sched_time,
        audio_duration=35.0,
        exclude_id=sched_id,
    )


def test_schedule_use_outro_schema_and_migration(tmp_path):
    """Verify use_outro column support in schedules table, default values, and auto-migration."""
    import sqlite3
    db_file = tmp_path / "test_outro_migration.db"

    # 1. Create legacy database without use_outro in schedules table
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            speaker_gender TEXT DEFAULT 'female',
            speed REAL DEFAULT 1.20,
            chime_rounds INTEGER DEFAULT 1,
            scheduled_time TEXT NOT NULL,
            repeat_pattern TEXT DEFAULT 'daily',
            specific_date TEXT,
            audio_path TEXT,
            audio_duration REAL DEFAULT 0.0,
            audio_hash TEXT,
            is_ready INTEGER DEFAULT 0,
            is_enabled INTEGER DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    cursor.execute(
        """
        INSERT INTO schedules (
            title, message, scheduled_time, created_at, updated_at
        ) VALUES ('Legacy Job', 'ข้อความเดิม', '2026-11-20T10:00:00', '2026-11-20T09:00:00', '2026-11-20T09:00:00')
        """
    )
    conn.commit()
    conn.close()

    # 2. Run init_db to trigger auto-migration
    init_db(db_file)

    # Verify legacy row now has use_outro=1
    sched = get_schedule(1, db_path=db_file)
    assert sched is not None
    assert sched.get("use_outro") == 1

    # 3. Create schedule with explicit use_outro=0
    future_time = datetime.now() + timedelta(minutes=30)
    s2 = create_schedule(
        title="Job No Outro",
        message="ไม่มีเสียงปิดท้าย",
        scheduled_time=future_time,
        use_outro=0,
        db_path=db_file,
    )
    sched2 = get_schedule(s2, db_path=db_file)
    assert sched2["use_outro"] == 0

    # 4. Update use_outro to 1
    update_schedule(s2, db_path=db_file, use_outro=1)
    sched2_updated = get_schedule(s2, db_path=db_file)
    assert sched2_updated["use_outro"] == 1

