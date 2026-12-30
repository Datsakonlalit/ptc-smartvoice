"""Runtime verification tests for the modular app/ refactoring and separated documentation."""

from pathlib import Path
import importlib
import re
import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.db import database
from app.audio.tts_thai import preprocess_thai_text
from main import app


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_modular_structure_and_root_cleanliness():
    """Verify refactored app/ package, categorized folders, and clean root."""
    assert config.BASE_DIR == PROJECT_ROOT

    expected_dirs = [
        "app/core",
        "app/db",
        "app/hardware",
        "app/audio",
        "app/scheduler",
        "app/api",
        "tools",
        "assets/audio",
        "assets/images",
        "assets/pdfs",
        "docs/rules",
        "docs/system",
        "docs/architecture",
        "docs/reports",
    ]
    for d in expected_dirs:
        assert (PROJECT_ROOT / d).is_dir(), f"Missing directory: {d}"

    legacy_root_files = [
        "config.py",
        "database.py",
        "hal.py",
        "gpio_relay.py",
        "rtc_time.py",
        "hardware_monitor.py",
        "audio_driver.py",
        "tts_thai.py",
        "scheduler_engine.py",
        "test.mp3",
        "test_edge.mp3",
        "test_pad.wav",
        "test_sapi.wav",
    ]
    for lf in legacy_root_files:
        assert not (PROJECT_ROOT / lf).exists(), f"Legacy/stray file still at root: {lf}"

    assert (PROJECT_ROOT / "main.py").is_file()
    assert (PROJECT_ROOT / "assets/audio/custom_chime.mp3").is_file()
    assert (PROJECT_ROOT / "assets/audio/custom_outro.wav").is_file()


def test_docs_separation_and_runtime_accuracy():
    """Verify docs/rules vs docs/system separation and that every documented file/route exists at runtime."""
    rules_doc = (PROJECT_ROOT / "docs/rules/WORKFLOW_RULES.md").read_text(encoding="utf-8")
    system_doc = (PROJECT_ROOT / "docs/system/CURRENT_SYSTEM.md").read_text(encoding="utf-8")
    docs_index = (PROJECT_ROOT / "docs/README.md").read_text(encoding="utf-8")

    assert "brainstorming" in rules_doc
    assert "verification-before-completion" in rules_doc
    assert "test-driven-development" in rules_doc
    assert "WORKFLOW_RULES.md" in docs_index
    assert "CURRENT_SYSTEM.md" in docs_index

    # Verify every concrete module/tool path mentioned in CURRENT_SYSTEM.md exists on disk
    referenced_paths = [
        "main.py",
        "app/core/config.py",
        "app/db/database.py",
        "app/hardware/hal.py",
        "app/hardware/gpio_relay.py",
        "app/hardware/rtc_time.py",
        "app/hardware/hardware_monitor.py",
        "app/audio/audio_driver.py",
        "app/audio/tts_thai.py",
        "app/scheduler/scheduler_engine.py",
        "app/api/main.py",
        "static/index.html",
        "tools/build_deploy_package.py",
        "tools/deploy_remote.py",
        "scripts/download_offline_model.py",
    ]
    for rel in referenced_paths:
        assert rel in system_doc, f"{rel} missing from CURRENT_SYSTEM.md"
        assert (PROJECT_ROOT / rel).is_file(), f"Documented path missing on disk: {rel}"

    # Verify all app.* modules import cleanly at runtime
    for mod_name in [
        "app.core.config",
        "app.db.database",
        "app.hardware.hal",
        "app.hardware.gpio_relay",
        "app.hardware.rtc_time",
        "app.hardware.hardware_monitor",
        "app.audio.audio_driver",
        "app.audio.tts_thai",
        "app.scheduler.scheduler_engine",
        "app.api.main",
    ]:
        mod = importlib.import_module(mod_name)
        assert mod is not None

    # Verify every documented API route is actually registered in FastAPI app
    registered_paths = {getattr(r, "path", "") for r in app.routes}
    documented_routes = [
        "/api/health",
        "/api/init",
        "/api/hardware/self-check",
        "/api/presets",
        "/api/schedules",
        "/api/schedules/calendar",
        "/api/tts/preview",
        "/api/broadcast/now",
        "/api/broadcast/instant",
        "/ws/status",
    ]
    for route in documented_routes:
        assert route in registered_paths, f"Documented route {route} not registered in FastAPI!"


def test_live_runtime_api_and_websocket(tmp_path, monkeypatch):
    """Real runtime verification against FastAPI app, SQLite WAL, Preset CRUD, TTS, and WebSocket."""
    db_file = tmp_path / "runtime_verify.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    database.init_db(db_file)

    assert preprocess_thai_text("ข้อความทดสอบบบบบบบ") == "ข้อความทดสอบบ"

    with TestClient(app) as client:
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] in ("ok", "healthy")

        r_init = client.get("/api/init")
        assert r_init.status_code == 200
        init_data = r_init.json()
        for key in ("presets", "schedules", "holidays", "pause", "server_time"):
            assert key in init_data

        r_hw = client.get("/api/hardware/self-check")
        assert r_hw.status_code == 200
        hw_data = r_hw.json()
        assert "checks" in hw_data

        # Preset CRUD lifecycle
        r_create = client.post(
            "/api/presets",
            json={
                "title": "ทดสอบ Runtime Verification",
                "text": "ประกาศทดสอบระบบจริง",
                "voice": "female",
                "speed": "1.00x",
                "use_chime": True,
                "repeats": 1,
            },
        )
        assert r_create.status_code == 200
        pid = r_create.json()["id"]

        r_toggle = client.patch(f"/api/presets/{pid}/toggle")
        assert r_toggle.status_code == 200
        assert r_toggle.json()["is_enabled"] in (0, False)

        r_del = client.delete(f"/api/presets/{pid}")
        assert r_del.status_code == 200

        r_set_get = client.get("/api/system/settings")
        assert r_set_get.status_code == 200
        assert "prewarm_seconds" in r_set_get.json()

        r_set_post = client.post(
            "/api/system/settings",
            json={
                "prewarm_seconds": 30,
                "cooldown_seconds": 15,
                "default_voice": "male",
                "default_speed": "1.20x",
                "default_use_chime": False,
                "default_use_outro": True,
            },
        )
        assert r_set_post.status_code == 200
        saved_settings = r_set_post.json()
        assert saved_settings["prewarm_seconds"] == 30
        assert saved_settings["cooldown_seconds"] == 15
        assert saved_settings["default_voice"] == "male"
        assert saved_settings["default_speed"] == "1.20x"
        assert saved_settings["default_use_chime"] is False

        # Real WebSocket telemetry frame check
        with client.websocket_connect("/ws/status") as ws:
            frame = ws.receive_json()
            assert "state" in frame
            assert "server_time" in frame
