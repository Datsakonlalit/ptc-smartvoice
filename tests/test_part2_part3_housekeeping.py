"""Unit tests for Part 2.2 (DB WAL Mode) & Part 3 (Housekeeping & Health API).

Tests:
1. SQLite WAL mode, PRAGMA synchronous=NORMAL, PRAGMA busy_timeout=5000.
2. /api/health endpoint reporting FastAPI, DB WAL, Scheduler, and Audio readiness.
3. 24/7 Housekeeping:
   - broadcast_logs / audit_logs retention (180 days).
   - Audio cache idle cleanup (> 30 days) and folder cap (> 500 MB).
   - Strict safeguard: Never delete chime_intro.wav, chime_outro.wav.
   - Monthly PRAGMA optimize; and VACUUM;.
   - RotatingFileHandler application logging (max 5 MB x 3 backups).
"""

import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Ensure root workspace is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.scheduler import scheduler_engine
from app.api.main import app


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Set up isolated test database, audio cache directory, and config overrides."""
    db_file = tmp_path / "test_housekeeping.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    log_file = tmp_path / "app.log"

    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    monkeypatch.setattr(config, "LOCAL_DATA_DIR", tmp_path)

    database.init_db(db_file)
    scheduler_engine.configure_rotating_logging(log_file)

    yield {
        "db_path": db_file,
        "cache_dir": cache_dir,
        "log_file": log_file,
        "tmp_path": tmp_path,
    }


def test_sqlite_wal_and_pragmas(isolated_env):
    """Verify SQLite WAL mode, synchronous=NORMAL, and busy_timeout=5000."""
    db_path = isolated_env["db_path"]
    conn = database.get_db_connection(db_path)
    cur = conn.cursor()

    cur.execute("PRAGMA journal_mode;")
    j_mode = cur.fetchone()[0]
    assert j_mode.lower() == "wal", f"Expected WAL mode, got {j_mode}"

    cur.execute("PRAGMA synchronous;")
    sync = cur.fetchone()[0]
    assert sync == 1 or str(sync).upper() == "NORMAL"

    cur.execute("PRAGMA busy_timeout;")
    timeout = cur.fetchone()[0]
    assert timeout == 5000, f"Expected busy_timeout=5000, got {timeout}"

    conn.close()


def test_api_health_endpoint(isolated_env):
    """Verify GET /api/health reports system readiness across all components."""
    client = TestClient(app)
    response = client.get("/api/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "ok"
    assert "timestamp" in data
    assert "services" in data

    # 1. FastAPI service
    assert data["services"]["fastapi"]["status"] == "ok"

    # 2. Database service (WAL check)
    db_svc = data["services"]["database"]
    assert db_svc["status"] == "ok"
    assert db_svc["details"]["journal_mode"] == "wal"
    assert db_svc["details"]["read_ok"] is True
    assert db_svc["details"]["write_ok"] is True
    assert db_svc["details"]["busy_timeout"] == 5000

    # 3. Scheduler service
    sched_svc = data["services"]["scheduler"]
    assert sched_svc["status"] == "ok"
    assert "state" in sched_svc["details"]
    assert "queue_size" in sched_svc["details"]

    # 4. Audio service
    audio_svc = data["services"]["audio"]
    assert audio_svc["status"] == "ok"
    assert audio_svc["details"]["cache_dir_exists"] is True


def test_cleanup_broadcast_logs_180_days(isolated_env):
    """Verify cleanup_broadcast_logs purges entries older than 180 days while keeping recent entries."""
    db_path = isolated_env["db_path"]
    conn = database.get_db_connection(db_path)
    cur = conn.cursor()

    old_ts = (datetime.now() - timedelta(days=200)).isoformat()
    recent_ts = (datetime.now() - timedelta(days=10)).isoformat()

    # Insert into broadcast_logs
    cur.execute(
        "INSERT INTO broadcast_logs (timestamp, title, message, status) VALUES (?, ?, ?, ?)",
        (old_ts, "Old Broadcast", "Old Msg", "SUCCESS"),
    )
    cur.execute(
        "INSERT INTO broadcast_logs (timestamp, title, message, status) VALUES (?, ?, ?, ?)",
        (recent_ts, "Recent Broadcast", "Recent Msg", "SUCCESS"),
    )

    # Insert into audit_logs
    cur.execute(
        "INSERT INTO audit_logs (timestamp, actor, action, status) VALUES (?, ?, ?, ?)",
        (old_ts, "system", "OLD_ACTION", "SUCCESS"),
    )
    cur.execute(
        "INSERT INTO audit_logs (timestamp, actor, action, status) VALUES (?, ?, ?, ?)",
        (recent_ts, "admin", "RECENT_ACTION", "SUCCESS"),
    )
    conn.commit()
    conn.close()

    purged = database.cleanup_broadcast_logs(days=180, db_path=db_path)
    assert purged == 2  # 1 from broadcast_logs + 1 from audit_logs

    # Verify remaining
    conn = database.get_db_connection(db_path)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) AS cnt FROM broadcast_logs")
    assert cur.fetchone()["cnt"] == 1
    cur.execute("SELECT COUNT(*) AS cnt FROM audit_logs")
    assert cur.fetchone()["cnt"] == 1
    conn.close()


def test_daily_audio_cache_cleanup_and_strict_chime_safeguards(isolated_env):
    """Verify audio cache cleanup idle > 30 days and strict protection of chime files & active schedules."""
    db_path = isolated_env["db_path"]
    cache_dir = isolated_env["cache_dir"]

    # Create test audio files
    chime_intro = cache_dir / "chime_intro.wav"
    chime_outro = cache_dir / "chime_outro.wav"
    custom_chime = cache_dir / "custom_school_chime.wav"
    active_sched_file = cache_dir / "active_announcement.wav"
    stale_file = cache_dir / "stale_temp_speech.wav"
    recent_file = cache_dir / "recent_temp_speech.wav"

    for f in (chime_intro, chime_outro, custom_chime, active_sched_file, stale_file, recent_file):
        f.write_bytes(b"RIFF" + b"\x00" * 1000)

    # Register active schedule using active_sched_file
    future_time = datetime.now() + timedelta(hours=2)
    database.create_schedule(
        title="Active Schedule",
        message="Test Msg",
        scheduled_time=future_time,
        audio_path=str(active_sched_file),
        skip_guard=True,
        db_path=db_path,
    )

    # Artificially age the files: 35 days old
    old_time = time.time() - (35 * 86400)
    os.utime(chime_intro, (old_time, old_time))
    os.utime(chime_outro, (old_time, old_time))
    os.utime(custom_chime, (old_time, old_time))
    os.utime(active_sched_file, (old_time, old_time))
    os.utime(stale_file, (old_time, old_time))

    # recent_file remains current
    engine = scheduler_engine.SchedulerEngine(db_path=db_path)
    deleted = engine.daily_audio_cache_cleanup(max_idle_days=30, cache_dir=cache_dir)

    assert deleted == 1  # Only stale_file should be deleted
    assert not stale_file.exists()

    # STRICT SAFEGUARDS: chime files and active schedule files must survive!
    assert chime_intro.exists(), "chime_intro.wav must never be deleted!"
    assert chime_outro.exists(), "chime_outro.wav must never be deleted!"
    assert custom_chime.exists(), "files with chime in name must never be deleted!"
    assert active_sched_file.exists(), "Active schedule audio must never be deleted!"
    assert recent_file.exists(), "Recent audio file must be preserved!"


def test_audio_cache_size_cap_cleanup(isolated_env):
    """Verify audio cache purges oldest non-chime files when folder size exceeds cap."""
    db_path = isolated_env["db_path"]
    cache_dir = isolated_env["cache_dir"]

    chime_file = cache_dir / "chime_intro.wav"
    chime_file.write_bytes(b"CHIME" * 2000)

    f1 = cache_dir / "large_audio_1.wav"
    f2 = cache_dir / "large_audio_2.wav"
    f3 = cache_dir / "large_audio_3.wav"

    f1.write_bytes(b"DATA1" * 10000)
    time.sleep(0.01)
    f2.write_bytes(b"DATA2" * 10000)
    time.sleep(0.01)
    f3.write_bytes(b"DATA3" * 10000)

    # Set very small folder cap: 0.05 MB (approx 50 KB)
    engine = scheduler_engine.SchedulerEngine(db_path=db_path)
    deleted = engine.daily_audio_cache_cleanup(max_idle_days=999, max_folder_mb=0.06, cache_dir=cache_dir)

    assert deleted >= 1
    assert chime_file.exists(), "chime file must never be deleted even under size limit pressure!"


def test_monthly_vacuum_and_daily_housekeeping(isolated_env):
    """Verify 24/7 daily housekeeping executes log purge, cache purge, and monthly vacuum."""
    db_path = isolated_env["db_path"]
    cache_dir = isolated_env["cache_dir"]

    engine = scheduler_engine.SchedulerEngine(db_path=db_path)
    results = engine.daily_housekeeping()

    assert "deleted_logs" in results
    assert "deleted_cache_files" in results
    assert results["vacuum_run"] is True  # First run sets vacuum

    # Verify last_monthly_vacuum state was stored in database
    last_vac = database.get_system_state("last_monthly_vacuum", db_path=db_path)
    assert last_vac is not None

    # Immediate second run within 30 days should skip vacuum to preserve SD card endurance
    results2 = engine.daily_housekeeping()
    assert results2["vacuum_run"] is False


def test_rotating_file_handler_configuration(isolated_env):
    """Verify RotatingFileHandler is configured with maxBytes=5MB, backupCount=3."""
    import logging
    from logging.handlers import RotatingFileHandler

    root_logger = logging.getLogger()
    rotating_handlers = [h for h in root_logger.handlers if isinstance(h, RotatingFileHandler)]
    assert len(rotating_handlers) >= 1

    handler = rotating_handlers[0]
    assert handler.maxBytes == 5 * 1024 * 1024
    assert handler.backupCount == 3
