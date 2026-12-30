from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import subprocess
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import tts_thai
from app.core import config
from app.db import database
from app.hardware import hardware_monitor, rtc_time
from app.services import node_hub
from tools import master_manager_core, pa_bridge_worker

REPO_ROOT = Path(__file__).resolve().parent.parent


# =============================================================================
# SET 1: P0 Stability Fixes
# =============================================================================

def test_rtc_info_caches_hwclock_for_at_least_60s(monkeypatch):
    monkeypatch.setattr(config, "SIMULATION", False)
    if hasattr(rtc_time, "clear_rtc_cache"):
        rtc_time.clear_rtc_cache()

    # Fake /dev/rtc0 existence
    orig_exists = Path.exists

    def fake_exists(self: Path) -> bool:
        if str(self).replace("\\", "/") == "/dev/rtc0":
            return True
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", fake_exists)

    calls = {"n": 0}
    mono = {"t": 1000.0}

    def fake_run_priv(cmd):
        calls["n"] += 1
        return subprocess.CompletedProcess(
            cmd, 0, stdout="2026-12-09 10:00:00.000000+07:00\n", stderr=""
        )

    monkeypatch.setattr(rtc_time, "_run_privileged", fake_run_priv)
    monkeypatch.setattr(rtc_time.time, "monotonic", lambda: mono["t"])

    info1 = rtc_time.get_rtc_info()
    assert info1["status"] == "HARDWARE_OK"
    assert calls["n"] == 1

    # Advance 10 seconds -> must use RAM cache, not spawn hwclock again
    mono["t"] = 1010.0
    info2 = rtc_time.get_rtc_info()
    assert info2["status"] == "HARDWARE_OK"
    assert calls["n"] == 1
    assert info2["rtc_time"] != info1["rtc_time"]  # extrapolated by +10s

    # Advance past 60 seconds -> must refresh from hwclock
    mono["t"] = 1065.0
    info3 = rtc_time.get_rtc_info()
    assert info3["status"] == "HARDWARE_OK"
    assert calls["n"] == 2


def test_hardware_monitor_skips_amixer_in_dispatch_only(monkeypatch):
    monkeypatch.setenv("DISPATCH_ONLY", "true")
    mon = hardware_monitor.HardwareMonitor()
    mon.is_linux = True
    mon.simulation = False
    mon.clear_cache()

    def forbid_subprocess(*args, **kwargs):
        raise AssertionError(f"subprocess.run should not be called in DISPATCH_ONLY mode: {args}")

    monkeypatch.setattr(hardware_monitor.subprocess, "run", forbid_subprocess)
    res = mon.get_speaker_jack_status(force_refresh=True)
    assert res["connected"] is True


def test_async_routes_use_to_thread_for_blocking_calls():
    src = (REPO_ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    # Ensure direct blocking calls are not used inside async routes
    for fn_name in (
        "generate_tts_preview",
        "create_new_schedule",
        "update_existing_schedule",
        "delete_existing_schedule",
        "toggle_schedule_state",
        "trigger_instant_broadcast",
        "sync_time_comparison",
    ):
        fn = getattr(api_main, fn_name)
        fn_src = inspect.getsource(fn)
        assert "tts_thai.synthesize_announcement(" not in fn_src, f"{fn_name} calls synthesize_announcement synchronously"
        assert "sync_chain_chimes_and_audio(" not in fn_src, f"{fn_name} calls sync_chain_chimes_and_audio synchronously"
        assert "rtc_time.sync_time_from_http(" not in fn_src, f"{fn_name} calls sync_time_from_http synchronously"
        assert "to_thread" in fn_src, f"{fn_name} should offload blocking work via asyncio.to_thread"
    assert "_telemetry_broadcast_loop" in src


def test_telemetry_broadcast_loop_single_status_and_parallel_send(monkeypatch):
    calls = {"realtime": 0}
    sent_payloads: list[tuple[str, str]] = []

    class FakeEngine:
        def get_realtime_status(self):
            calls["realtime"] += 1
            return {"state": "STANDBY", "tick": calls["realtime"]}

    class FakeWS:
        def __init__(self, name: str):
            self.name = name

        async def send_text(self, text: str):
            sent_payloads.append((self.name, text))

        async def send_json(self, data):
            sent_payloads.append((self.name, json.dumps(data)))

    ws1, ws2 = FakeWS("ws1"), FakeWS("ws2")
    monkeypatch.setattr(api_main, "_active_websockets", {ws1, ws2})
    monkeypatch.setattr(rtc_time, "get_rtc_info", lambda: {"status": "SIMULATED_OK"})
    monkeypatch.setattr(
        hardware_monitor.get_hardware_monitor(),
        "get_status",
        lambda: {"healthy": True},
    )
    monkeypatch.setattr(api_main, "_get_nodes_summary", lambda: {"online": 1, "total": 1})

    async def run_once():
        await api_main._broadcast_telemetry_once(FakeEngine())

    asyncio.run(run_once())
    assert calls["realtime"] == 1
    assert len(sent_payloads) == 2
    parsed = json.loads(sent_payloads[0][1])
    assert parsed["state"] == "STANDBY"
    assert parsed["telemetry"]["state"] == "STANDBY"
    assert sent_payloads[0][1] == sent_payloads[1][1]


def test_get_node_cached_audio_per_hash_lock_prevents_ffmpeg_stampede(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path)
    monkeypatch.setenv("NODE_TOKEN", "test-node-token")
    monkeypatch.setenv("NODE_AUDIO_SAMPLE_RATE", "22050")

    sha = "a" * 64
    src_wav = tmp_path / f"{sha}.wav"
    src_wav.write_bytes(b"RIFF" + b"\x00" * 100)

    ffmpeg_calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        ffmpeg_calls["n"] += 1
        out_path = Path(cmd[-1])
        import time as _t
        _t.sleep(0.05)
        out_path.write_bytes(b"RIFF" + b"\x01" * 100)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(api_main.shutil, "which", lambda name: "ffmpeg")
    monkeypatch.setattr(api_main.subprocess, "run", fake_run)

    class FakeRequest:
        headers = {"x-node-token": "test-node-token"}

    async def fire_concurrent():
        return await asyncio.gather(
            *(api_main.get_node_cached_audio(sha, FakeRequest(), sr=22050) for _ in range(5))
        )

    responses = asyncio.run(fire_concurrent())
    assert len(responses) == 5
    assert ffmpeg_calls["n"] == 1, f"Expected single ffmpeg execution, got {ffmpeg_calls['n']}"


def test_trigger_instant_broadcast_prewarms_22k_wav():
    fn_src = inspect.getsource(api_main.trigger_instant_broadcast)
    assert "_prewarm_22k_wav_background" in fn_src


def test_sha256_file_streaming_and_no_audio_read_bytes(tmp_path):
    data = b"PTC-SmartVoice-Test-Chunk-" * 10000  # ~260KB
    f = tmp_path / "sample.wav"
    f.write_bytes(data)

    expected = hashlib.sha256(data).hexdigest()
    actual = api_main._sha256_file_streaming(f)
    assert actual == expected

    src = (REPO_ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    for line in src.splitlines():
        if "hashlib.sha256(" in line:
            assert "read_bytes()" not in line, f"Found read_bytes() in sha256 calculation: {line}"


def test_lifespan_guards_lighting_cfg_mod_none():
    src = inspect.getsource(api_main.lifespan)
    assert "lighting_cfg_mod is not None" in src


def test_master_manager_subprocess_hidden_kwargs_and_fast_sync_paths():
    kw = master_manager_core._subprocess_hidden_kwargs()
    assert isinstance(kw, dict)
    if master_manager_core.os.name == "nt":
        assert "creationflags" in kw



def test_pa_bridge_worker_win_install_tailscale_handles_dict(monkeypatch):
    monkeypatch.setattr(
        master_manager_core,
        "install_tailscale_windows",
        lambda: {"ok": True, "returncode": 0, "stdout": "Tailscale installed", "stderr": ""},
    )
    res = pa_bridge_worker.handle_operation("job-ts-1", "win_install_tailscale", {})
    assert res["ok"] is True
    assert "message" in res


def test_install_master_lite_uses_py_bin_and_no_access_log():
    sh_text = (REPO_ROOT / "setup" / "master-orangepi-lite" / "install_master_lite.sh").read_text(encoding="utf-8")
    assert "python3 -c 'import secrets" not in sh_text
    assert '"$PY_BIN" -c \'import secrets' in sh_text
    assert "--no-access-log" in sh_text


def test_tts_thai_imports_sys():
    assert hasattr(tts_thai, "sys")


# =============================================================================
# SET 2: SD Card Write Reduction & ESP32 Firmware Fixes
# =============================================================================

def test_node_hub_heartbeat_in_memory_skips_redundant_sqlite_writes(tmp_path, monkeypatch):
    db_file = tmp_path / "nodes_perf.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    hub = node_hub.NodeHub()
    hub.handle_register("esp32-z1", {"name": "Zone 1", "ip": "192.168.1.50"})

    write_calls = {"n": 0}
    orig_update = database.update_node_heartbeat

    def tracked_update(*args, **kwargs):
        write_calls["n"] += 1
        return orig_update(*args, **kwargs)

    monkeypatch.setattr(database, "update_node_heartbeat", tracked_update)

    now = {"t": 100.0}
    monkeypatch.setattr(node_hub.time, "monotonic", lambda: now["t"])

    # 10 heartbeats with only cpu_temp changing -> only 1st writes to SQLite
    for i in range(10):
        now["t"] = 100.0 + i * 15.0
        hub.handle_heartbeat(
            "esp32-z1",
            {
                "state": "STANDBY",
                "relay": 0,
                "cpu_temp": 42.0 + i * 0.1,
                "disk_free_mb": 100,
                "ip": "192.168.1.50",
                "volume": 80,
            },
        )
    assert write_calls["n"] == 1

    # Live telemetry reflects latest cpu_temp in RAM
    live = hub.get_live_telemetry("esp32-z1")
    assert live is not None
    assert abs(live["cpu_temp"] - 42.9) < 0.01

    # Relay state changes -> immediate SQLite flush
    now["t"] += 15.0
    hub.handle_heartbeat(
        "esp32-z1",
        {"state": "BROADCASTING", "relay": 1, "cpu_temp": 43.0, "ip": "192.168.1.50", "volume": 80},
    )
    assert write_calls["n"] == 2

    # 15 minutes (900s) later with same values -> periodic SQLite flush
    now["t"] += 905.0
    hub.handle_heartbeat(
        "esp32-z1",
        {"state": "BROADCASTING", "relay": 1, "cpu_temp": 43.5, "ip": "192.168.1.50", "volume": 80},
    )
    assert write_calls["n"] == 3


def test_database_batch_app_settings_and_cache_invalidation(tmp_path, monkeypatch):
    db_file = tmp_path / "settings_cache.db"
    database.init_db(db_file)

    conn_count = {"n": 0}
    orig_get_conn = database.get_db_connection

    def counting_conn(db_path=None):
        conn_count["n"] += 1
        return orig_get_conn(db_path)

    monkeypatch.setattr(database, "get_db_connection", counting_conn)

    # First call: 1 connection (batch read, NOT 9 connections!)
    s1 = database.get_app_settings(db_path=db_file)
    assert conn_count["n"] == 1

    # Repeated calls: 0 additional connections (served from RAM cache)
    for _ in range(5):
        s2 = database.get_app_settings(db_path=db_file)
        assert s2 == s1
    assert conn_count["n"] == 1

    # Write invalidates cache immediately
    database.save_app_settings({"prewarm_seconds": 7}, db_path=db_file)
    s3 = database.get_app_settings(db_path=db_file)
    assert s3["prewarm_seconds"] == 7

    # Schedules & holidays cache invalidation on write
    sched_id = database.create_schedule(
        title="Cache Test",
        message="ทดสอบแคช",
        scheduled_time="2026-12-10T08:30:00",
        audio_duration=5.0,
        skip_guard=True,
        db_path=db_file,
    )
    assert len(database.list_schedules(db_path=db_file)) == 1
    database.delete_schedule(sched_id, db_path=db_file)
    assert len(database.list_schedules(db_path=db_file)) == 0

    hid = database.create_holiday(
        name="วันหยุดทดสอบ",
        start_date="2026-12-31",
        end_date="2026-12-31",
        db_path=db_file,
    )
    assert any(h["id"] == hid for h in database.list_holidays(db_path=db_file))
    database.delete_holiday(hid, db_path=db_file)
    assert not any(h["id"] == hid for h in database.list_holidays(db_path=db_file))


def test_database_ensure_nodes_table_not_run_every_query(tmp_path, monkeypatch):
    db_file = tmp_path / "nodes_once.db"
    database.init_db(db_file)

    ensure_calls = {"n": 0}
    orig_ensure = database._ensure_nodes_table

    def tracked_ensure(conn):
        ensure_calls["n"] += 1
        return orig_ensure(conn)

    monkeypatch.setattr(database, "_ensure_nodes_table", tracked_ensure)

    database.list_nodes(db_path=db_file)
    database.list_nodes(db_path=db_file)
    database.list_nodes(db_path=db_file)
    assert ensure_calls["n"] == 0


def test_esp32_firmware_main_cpp_prewarm_disconnect_and_self_test_guard():
    main_cpp = (REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp").read_text(encoding="utf-8")
    # 1. self_test must reject when nodeState != NodeState::STANDBY
    st_idx = main_cpp.index('strcmp(cmd, "self_test") == 0')
    st_block = main_cpp[st_idx : st_idx + 600]
    assert "nodeState != NodeState::STANDBY" in st_block

    # 2. WStype_DISCONNECTED must handle PRE_WARM (cancel/reset state)
    disc_idx = main_cpp.index("case WStype_DISCONNECTED:")
    disc_block = main_cpp[disc_idx : disc_idx + 700]
    assert "NodeState::PRE_WARM" in disc_block

    # 3. executeStreamingJob must ensure relay is ON before streaming
    exec_idx = main_cpp.index("void executeStreamingJob()")
    exec_block = main_cpp[exec_idx : exec_idx + 400]
    assert "relay.isOn()" in exec_block or "relay.set(true" in exec_block


def test_esp32_firmware_wav_streamer_alignment_and_chunk_size():
    ws_cpp = (REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "wav_streamer.cpp").read_text(encoding="utf-8")
    assert "kReadChunkBytes = 4096" in ws_cpp
    assert "carryLen" in ws_cpp or "carryBuf" in ws_cpp
    # Retry loop should poll onChunkPoll instead of bare delay(500)
    assert "delay(500);" not in ws_cpp


# =============================================================================
# SET 3: Web UI & Desktop App Speed
# =============================================================================

def test_serve_dashboard_etag_304_and_pre_gzip_cache(monkeypatch):
    monkeypatch.setattr(api_main.security, "is_auth_required", lambda req, cfg: False)
    client = TestClient(api_main.app)

    r1 = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag, "GET / must return ETag header"
    assert r1.headers.get("cache-control", "").lower() == "no-cache"
    assert r1.headers.get("content-encoding") == "gzip"

    r2 = client.get("/", headers={"If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""


def test_desktop_index_html_fingerprint_skips_redundant_render():
    html = (REPO_ROOT / "desktop-rust" / "dist" / "index.html").read_text(encoding="utf-8")
    idx = html.index("function renderZonesCards(nodes)")
    block = html[idx : idx + 1500]
    assert "lastZonesFingerprint" in block or "zonesFingerprint" in block


def test_init_db_recreates_nodes_table_after_db_file_deleted(tmp_path):
    from app.db import database

    db_file = tmp_path / "recreate_nodes.db"
    database.init_db(db_file)
    assert database.list_nodes(db_file) == []

    # Simulate DB file deletion & re-init at the exact same path
    db_file.unlink()
    database.init_db(db_file)
    assert database.list_nodes(db_file) == []


def test_serve_dashboard_handles_weak_etag_for_cloudflare(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import main as api_main
    from app.core import config

    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html><body>Weak ETag Test</body></html>", encoding="utf-8")

    monkeypatch.setattr(api_main, "STATIC_DIR", static_dir)
    monkeypatch.setattr(
        config,
        "load_runtime_config",
        lambda *a, **kw: {
            "pa_api_key": "",
            "admin_username": "admin",
            "admin_password": "",
            "admin_password_hash": "",
            "session_secret": "test-secret",
            "node_token": "",
            "dispatch_only": False,
        },
    )
    api_main._STATIC_HTML_CACHE.clear()

    client = TestClient(api_main.app)
    r1 = client.get("/")
    assert r1.status_code == 200
    etag = r1.headers["etag"]

    r_weak = client.get("/", headers={"If-None-Match": f"W/{etag}"})
    assert r_weak.status_code == 304
    r_star = client.get("/", headers={"If-None-Match": "*"})
    assert r_star.status_code == 304


def test_esp32_self_test_rejection_uses_valid_symbol_and_preserves_active_job():
    from app.services.node_hub import NodeHub

    src = (REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp").read_text(encoding="utf-8")
    assert "stateToString" not in src
    assert "stateToProtocolName(nodeState)" in src
    assert 'sendSimpleEvent("self_test_rejected"' in src

    hub = NodeHub()
    asyncio.run(hub.connect("esp32-1", object()))
    ev = hub.register_dispatched_job("job-1", ["esp32-1"], expected_duration_sec=30.0)
    assert hub.has_active_broadcast() is True
    assert not ev.is_set()

    # Non-terminal self_test_rejected event must NOT cancel active broadcast job
    hub.handle_node_event("esp32-1", "self_test_rejected", {"job_id": ""})
    assert hub.has_active_broadcast() is True
    assert not ev.is_set()
