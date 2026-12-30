import os
import sys
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.db.database import init_db
from app.api import main
from app.scheduler import scheduler_engine


@pytest.fixture(autouse=True)
def setup_load_test_env(tmp_path, monkeypatch):
    test_db = tmp_path / "test_load.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


def test_api_concurrent_load_and_latency(tmp_path):
    """Part 4.2 Load Test: Simulate 30-50 concurrent API requests.
    Verify:
    1. 100% of concurrent requests return HTTP 200 without DB locking or crashes.
    2. Average response time < 300ms across all requests.
    3. Memory consumption remains stable without leaks during burst traffic.
    4. Scheduler precision and state machine integrity remain unaffected.
    """
    tracemalloc.start()
    mem_before, _ = tracemalloc.get_traced_memory()

    with TestClient(main.app) as client:
        # Seed several schedules directly in DB
        test_cache = Path(config.AUDIO_CACHE_DIR)
        for i in range(5):
            sched_time = datetime.now() + timedelta(minutes=10 + i)
            database.create_schedule(
                title=f"Load Test Schedule {i}",
                message=f"ข้อความทดสอบโหลด {i}",
                scheduled_time=sched_time,
                audio_path=str(test_cache / f"dummy_{i}.wav"),
                audio_duration=2.0,
                is_ready=1,
                is_enabled=1,
                skip_guard=True,
                db_path=config.DB_PATH,
            )

        endpoints = [
            "/api/status",
            "/api/schedules",
            "/api/presets",
            "/api/holidays",
            "/api/logs?limit=20",
        ]

        # Warmup ASGI application and database connection to prevent cold-start distortion
        client.get("/api/status")

        num_requests = 50
        latencies = []
        statuses = []

        def _make_request(idx):
            endpoint = endpoints[idx % len(endpoints)]
            t0 = time.perf_counter()
            resp = client.get(endpoint)
            t_elapsed = (time.perf_counter() - t0) * 1000.0  # ms
            return resp.status_code, t_elapsed

        with ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(_make_request, i) for i in range(num_requests)]
            for fut in as_completed(futures):
                status_code, elapsed_ms = fut.result()
                statuses.append(status_code)
                latencies.append(elapsed_ms)

        # 1. 100% of requests succeeded
        assert len(statuses) == num_requests
        assert all(s == 200 for s in statuses), f"Failed requests: {[s for s in statuses if s != 200]}"

        # 2. Average response time < 300ms
        avg_latency = sum(latencies) / len(latencies)
        max_latency = max(latencies)
        assert avg_latency < 300.0, f"Average latency {avg_latency:.2f}ms exceeds 300ms threshold"

        # 3. Memory stability check
        mem_after, peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        mem_growth_mb = (mem_after - mem_before) / (1024 * 1024)
        assert mem_growth_mb < 50.0, f"Excessive memory growth of {mem_growth_mb:.2f}MB detected"

        # 4. Scheduler state machine integrity
        engine = scheduler_engine.get_scheduler_engine()
        assert engine.current_state in [
            scheduler_engine.SystemState.STANDBY,
            scheduler_engine.SystemState.WARMING_UP,
        ]


def test_api_concurrent_write_and_read_stress(tmp_path):
    """Stress test concurrent mix of reads and writes (toggles, creates, reads)
    to confirm SQLite WAL mode handles concurrent write contention gracefully.
    """
    with TestClient(main.app) as client:
        # Create initial schedule directly in DB
        sched_time = datetime.now() + timedelta(hours=2)
        sched_id = database.create_schedule(
            title="Stress Target",
            message="ข้อความสำหรับทดสอบความทนทาน",
            scheduled_time=sched_time,
            audio_path=str(Path(config.AUDIO_CACHE_DIR) / "stress.wav"),
            audio_duration=2.0,
            is_ready=1,
            is_enabled=1,
            skip_guard=True,
            db_path=config.DB_PATH,
        )

        def _worker_op(i):
            if i % 3 == 0:
                # Toggle
                r = client.patch(f"/api/schedules/{sched_id}/toggle")
            elif i % 3 == 1:
                # Read calendar
                r = client.get("/api/schedules/calendar?mode=day")
            else:
                # Read status
                r = client.get("/api/status")
            return r.status_code

        with ThreadPoolExecutor(max_workers=10) as executor:
            results = list(executor.map(_worker_op, range(30)))

        assert all(code == 200 for code in results), f"Errors in concurrent read/write stress: {results}"
