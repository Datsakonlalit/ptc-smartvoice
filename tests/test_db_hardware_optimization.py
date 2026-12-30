"""Tests for Database PRAGMAs, /api/init batching, and Hardware Monitor 5s TTL smart caching."""

import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.db import database
from app.hardware import hardware_monitor
from app.api.main import app


def test_database_pragmas_and_optimization(tmp_path, monkeypatch):
    """Verify SQLite WAL, synchronous=NORMAL, busy_timeout=5000, temp_store=MEMORY, cache_size=-4000."""
    db_file = tmp_path / "test_pragmas.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    conn = database.get_db_connection(db_file)
    cur = conn.cursor()

    cur.execute("PRAGMA journal_mode;")
    assert cur.fetchone()[0].lower() == "wal"

    cur.execute("PRAGMA synchronous;")
    sync = cur.fetchone()[0]
    assert sync == 1 or str(sync).upper() == "NORMAL"

    cur.execute("PRAGMA busy_timeout;")
    assert cur.fetchone()[0] == 5000

    cur.execute("PRAGMA temp_store;")
    assert cur.fetchone()[0] == 2  # 2 corresponds to MEMORY

    cur.execute("PRAGMA cache_size;")
    assert cur.fetchone()[0] == -4000

    conn.close()


def test_get_init_bundle_and_api_init(tmp_path, monkeypatch):
    """Verify get_init_bundle retrieves all required initialization states in a single batch."""
    db_file = tmp_path / "test_bundle.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    # Add preset and schedule
    p_id = database.create_preset("Test Preset", "ข้อความทดสอบ", db_path=db_file)
    s_id = database.create_schedule("Test Schedule", "ประกาศทดสอบ", "2026-11-25T10:00:00", skip_guard=True, db_path=db_file)

    bundle = database.get_init_bundle(db_path=db_file)
    assert "master_pause" in bundle
    assert "presets" in bundle
    assert "holidays" in bundle
    assert "schedules" in bundle
    assert "recent_logs" in bundle

    assert any(p["id"] == p_id for p in bundle["presets"])
    assert any(s["id"] == s_id for s in bundle["schedules"])

    client = TestClient(app)
    res = client.get("/api/init")
    assert res.status_code == 200
    data = res.json()
    assert "pause" in data
    assert "paused" in data
    assert "presets" in data
    assert "holidays" in data
    assert "schedules" in data
    assert "calendar_events" in data
    assert "server_time" in data


def test_hardware_monitor_smart_cache_ttl():
    """Verify 5-second TTL cache on routine polling and bypass on force_refresh."""
    monitor = hardware_monitor.get_hardware_monitor()
    monitor.reset_simulation()

    # Initial read populates cache
    s1 = monitor.get_speaker_jack_status(force_refresh=False)
    assert s1["connected"] is True
    t1 = monitor._jack_cache_time
    assert t1 > 0

    # Modify simulated state directly without clear_cache
    monitor._sim_jack_connected = False

    # Within 5s TTL, routine read returns cached True
    s2 = monitor.get_speaker_jack_status(force_refresh=False)
    assert s2["connected"] is True, "Should return cached status within 5s TTL"
    assert monitor._jack_cache_time == t1

    # force_refresh=True bypasses cache and reads current hardware/sim state
    s3 = monitor.get_speaker_jack_status(force_refresh=True)
    assert s3["connected"] is False, "force_refresh must bypass cache and return fresh state"
    assert monitor._jack_cache_time >= t1

    # Reset
    monitor.reset_simulation()
    assert monitor._sim_jack_connected is True
