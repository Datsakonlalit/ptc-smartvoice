"""Chaos & Fault-Injection Resilience Test Suite.

Covers 9 real-world failure modes discovered via chaos probing:
1. Corrupt schedule row (`scheduled_time='NOT-A-DATE'`) must never brick boot, API, calendar, or healthy schedules.
2. Scheduler event-loop restart must rebind `broadcast_queue` & APScheduler cleanly without spin/crash.
3. NodeHub flapping reconnect mid-broadcast must immediately release stale active broadcast jobs.
4. Malformed WebSocket frames / non-numeric telemetry on `/ws/node/{id}` must never kill the connection.
5. Holiday POST/PUT must reject invalid calendar dates (e.g. 2026-02-31) and reversed ranges (end < start).
6. Thai TTS preprocessor must strip ASCII control/null bytes (`\x00`..`\x1f`) so subprocess/env never crashes.
7. `esp32_ota_update` must validate ESP32 `0xE9` magic byte, size limits, and protected board IP before networking.
8. ESP32-C3 firmware `POST /api/ota` must validate `0xE9` magic byte and avoid double Update.end/Update.abort.
9. `pa_bridge_worker` must block protected board IP `192.168.100.254` on OTA, fleet OTA targets, and USB provision.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import tts_thai
from app.audio.audio_driver import AudioDriver
from app.core import config
from app.db import database
from app.hardware.gpio_relay import GPIORelayController
from app.scheduler.scheduler_engine import SchedulerEngine
from app.services.node_hub import NodeHub
from tools import master_manager_core as core
from tools import pa_bridge_worker as bridge

ROOT_DIR = Path(__file__).resolve().parent.parent


def _patch_open_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "")
    monkeypatch.setenv("PA_API_KEY", "")
    monkeypatch.setenv("NODE_TOKEN", "")
    monkeypatch.setenv("DISPATCH_ONLY", "false")


def test_corrupt_schedule_row_never_bricks_boot_api_calendar_or_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "corrupt_sched.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    database.init_db(db_file)

    dummy_wav = cache_dir / "healthy.wav"
    dummy_wav.write_bytes(b"RIFF" + b"\x00" * 64)
    future_dt = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)
    healthy_id = database.create_schedule(
        title="Healthy Schedule",
        message="ประกาศปกติ",
        scheduled_time=future_dt.isoformat(),
        repeat_pattern="daily",
        audio_path=str(dummy_wav),
        audio_duration=5.0,
        is_ready=1,
        is_enabled=1,
        db_path=db_file,
    )

    # Inject corrupt row directly into SQLite (simulating DB migration/corruption)
    conn = sqlite3.connect(db_file)
    conn.execute(
        """INSERT INTO schedules
        (title, message, speaker_gender, speed, chime_rounds, use_outro,
         scheduled_time, repeat_pattern, specific_date, audio_duration,
         audio_path, is_ready, is_enabled, target_nodes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "Corrupt Row",
            "bad",
            "female",
            1.0,
            1,
            1,
            "NOT-A-DATE",
            "daily",
            "",
            None,
            "",
            1,
            1,
            "{bad-json",
            "2026-12-14T00:00:00",
            "2026-12-14T00:00:00",
        ),
    )
    conn.commit()
    conn.close()
    database.invalidate_db_caches(db_file)

    # 1. Server lifespan boot (including recover_on_boot) MUST NOT crash
    with TestClient(api_main.app) as client:
        r_init = client.get("/api/init")
        assert r_init.status_code == 200
        assert any(s["id"] == healthy_id for s in r_init.json()["schedules"])

        # 2. Calendar endpoint MUST return 200 and cap excessive date spans safely
        r_cal = client.get("/api/schedules/calendar?start_date=2026-12-01&end_date=2026-12-07")
        assert r_cal.status_code == 200
        cal_events = r_cal.json()
        assert isinstance(cal_events, list) and any(ev["schedule_id"] == healthy_id for ev in cal_events)

        r_huge = client.get("/api/schedules/calendar?start_date=1900-01-01&end_date=2100-01-01")
        assert r_huge.status_code == 200
        # Range must be capped (not 73,000 days!)
        assert len(r_huge.json()) <= 450

    # 3. Scheduler & DB helpers must survive corrupt row and still evaluate healthy rows
    eng = SchedulerEngine(relay=GPIORelayController(db_path=db_file), audio_driver=AudioDriver(), db_path=db_file)
    try:
        asyncio.run(eng.recover_on_boot())
        asyncio.run(eng.check_schedules_tick(simulated_now=future_dt))
        eng._check_smart_relay_hold()
        database.check_schedule_window_guard(
            (future_dt + timedelta(hours=2)).isoformat(), 10.0, db_path=db_file
        )
        api_main.compute_schedule_chaining(future_dt + timedelta(hours=2), 10.0, "daily", None, db_path=db_file)
        api_main.sync_chain_chimes_and_audio(db_path=db_file)
    finally:
        eng.shutdown()


def test_scheduler_event_loop_restart_rebinds_queue_and_shutdown_never_crashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "loop_rebind.db"
    database.init_db(db_file)
    eng = SchedulerEngine(relay=GPIORelayController(db_path=db_file), audio_driver=AudioDriver(), db_path=db_file)

    async def _boot_cycle_1():
        eng.start()
        await asyncio.sleep(0.05)
        # Simulate abrupt loop close WITHOUT calling shutdown first (e.g. crash/lifespan abort)

    asyncio.run(_boot_cycle_1())

    # Cycle 2 on a brand-new event loop: start() must rebind queue & scheduler cleanly,
    # and shutdown() must NOT raise RuntimeError('Event loop is closed')
    async def _boot_cycle_2():
        eng.start()
        await asyncio.sleep(0.15)
        assert eng._queue_worker_task is not None and not eng._queue_worker_task.done()
        eng.shutdown()

    asyncio.run(_boot_cycle_2())
    # Calling shutdown again when no loop is running must also be safe
    eng.shutdown()


def test_nodehub_flapping_reconnect_clears_stale_active_job_immediately() -> None:
    async def _run() -> bool:
        hub = NodeHub()
        ws1, ws2 = MagicMock(), MagicMock()

        async def _noop(*_a, **_kw):
            return None

        ws1.close = _noop
        await hub.connect("esp32-zone-1", ws1)
        hub.register_dispatched_job("job-flap", ["esp32-zone-1"], expected_duration_sec=60.0)
        assert hub.has_active_broadcast() is True

        # Node reboots / Wi-Fi reconnects on ws2 before old ws1 disconnect fires
        await hub.connect("esp32-zone-1", ws2)
        hub.disconnect("esp32-zone-1", ws1)
        return hub.has_active_broadcast()

    assert asyncio.run(_run()) is False


def test_ws_node_malformed_frames_and_bad_telemetry_never_kill_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    monkeypatch.setenv("NODE_TOKEN", "chaos-test-token")
    db_file = tmp_path / "ws_chaos.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    with TestClient(api_main.app) as client:
        with client.websocket_connect("/ws/node/chaos-node", headers={"x-node-token": "chaos-test-token"}) as ws:
            ws.send_text("{not valid json")
            ws.send_text("null")
            ws.send_text("[]")
            ws.send_text(
                json.dumps(
                    {
                        "event": "heartbeat",
                        "state": "STANDBY",
                        "relay": "bad-int",
                        "cpu_temp": "not-a-float",
                        "disk_free_mb": "nan",
                        "volume": "bad",
                    }
                )
            )
            ack_hb = ws.receive_json()
            assert ack_hb.get("cmd") == "heartbeat_ack"

            ws.send_text(json.dumps({"event": "register", "name": "Chaos Node", "mac": "AA:BB:CC:DD:EE:FF"}))
            ack_reg = ws.receive_json()
            assert ack_reg.get("cmd") == "time_sync"


def test_holidays_reject_invalid_calendar_dates_and_reversed_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "holiday_val.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    with TestClient(api_main.app) as client:
        r_bad = client.post("/api/holidays", json={"name": "Bad", "start_date": "2026-02-31", "end_date": "2026-02-31"})
        assert r_bad.status_code == 400

        r_rev = client.post("/api/holidays", json={"name": "Rev", "start_date": "2026-12-25", "end_date": "2026-12-20"})
        assert r_rev.status_code == 400

        r_ok = client.post("/api/holidays", json={"name": "OK", "start_date": "2026-12-25", "end_date": "2026-12-26"})
        assert r_ok.status_code == 200
        hid = r_ok.json()["id"]

        r_put_bad = client.put(f"/api/holidays/{hid}", json={"start_date": "2026-99-99"})
        assert r_put_bad.status_code == 400

        r_put_rev = client.put(f"/api/holidays/{hid}", json={"end_date": "2026-12-20"})
        assert r_put_rev.status_code == 400


def test_tts_preprocess_strips_null_and_control_bytes() -> None:
    cleaned = tts_thai.preprocess_thai_text("ทดสอบ\x00\x01\x07\x1fข้อความ")
    assert "\x00" not in cleaned
    assert "\x01" not in cleaned
    assert "\x07" not in cleaned
    assert "\x1f" not in cleaned
    assert "ทดสอบ" in cleaned and "ข้อความ" in cleaned


def test_esp32_ota_rejects_invalid_magic_oversized_and_protected_ip(tmp_path: Path) -> None:
    bad_magic = tmp_path / "not_fw.bin"
    bad_magic.write_bytes(b"NOT_ESP32_FW" * 200)
    r1 = core.esp32_ota_update("192.168.1.250", bad_magic, timeout=0.5)
    assert r1["ok"] is False
    assert "0xe9" in r1["error"].lower() or "magic" in r1["error"].lower()

    tiny = tmp_path / "tiny.bin"
    tiny.write_bytes(b"\xE9" + b"\x00" * 100)
    r2 = core.esp32_ota_update("192.168.1.250", tiny, timeout=0.5)
    assert r2["ok"] is False

    too_big = tmp_path / "too_big.bin"
    too_big.write_bytes(b"\xE9" + b"\x00" * 2_000_000)
    r3 = core.esp32_ota_update("192.168.1.250", too_big, timeout=0.5)
    assert r3["ok"] is False

    valid_bin = tmp_path / "valid.bin"
    valid_bin.write_bytes(b"\xE9" + b"\x00" * 4096)
    with pytest.raises(ValueError):
        core.esp32_ota_update("192.168.100.254", valid_bin, timeout=0.5)


def test_esp32_firmware_ota_validates_magic_byte_and_avoids_double_abort() -> None:
    src = (ROOT_DIR / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp").read_text(encoding="utf-8")
    assert "0xE9" in src, "POST /api/ota must validate ESP32 image magic byte 0xE9 on first chunk"
    assert "writeFailed" in src, "POST /api/ota must track writeFailed to avoid double Update.end/Update.abort"


def test_pa_bridge_worker_blocks_protected_board_on_ota_fleet_and_provision() -> None:
    for op, params in [
        ("esp32_ota_update", {"ip": "192.168.100.254"}),
        ("esp32_ota_fleet_update", {"targets": [{"ip": "192.168.100.254"}]}),
        ("esp32_provision_usb", {"com_port": "COM10", "master_host": "192.168.100.254"}),
    ]:
        with pytest.raises(PermissionError):
            bridge._assert_not_protected_target(op, params)
