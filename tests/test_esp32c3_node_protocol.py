import hashlib
import re
import struct
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.core import config as app_config
from app.db import database

REPO_ROOT = Path(__file__).resolve().parent.parent
FW_DIR = REPO_ROOT / "firmware" / "esp32c3_pa_node"


def _make_mono_wav_bytes(sample_rate: int = 22050, frames: int = 2205) -> bytes:
    """Create a minimal valid 16-bit mono PCM WAV in memory."""
    import io

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * frames, *([1000, -1000] * (frames // 2) + ([0] if frames % 2 else []))))
    return buf.getvalue()


def test_firmware_required_files_exist():
    expected = [
        FW_DIR / "platformio.ini",
        FW_DIR / "README.md",
        FW_DIR / "src" / "config.h.example",
        FW_DIR / "src" / "relay_ctrl.h",
        FW_DIR / "src" / "relay_ctrl.cpp",
        FW_DIR / "src" / "oled_ui.h",
        FW_DIR / "src" / "oled_ui.cpp",
        FW_DIR / "src" / "wav_streamer.h",
        FW_DIR / "src" / "wav_streamer.cpp",
        FW_DIR / "src" / "main.cpp",
    ]
    missing = [str(p.relative_to(REPO_ROOT)) for p in expected if not p.is_file()]
    assert not missing, f"Missing firmware files: {missing}"


def test_firmware_gpio_pinout_has_zero_conflicts_and_safe_relay():
    cfg_path = FW_DIR / "src" / "config.h.example"
    assert cfg_path.is_file(), "config.h.example not found"
    text = cfg_path.read_text(encoding="utf-8")

    def _extract_int(macro: str) -> int:
        m = re.search(rf"^\s*#define\s+{macro}\s+(\d+)\b", text, re.MULTILINE)
        assert m, f"Macro {macro} not found in config.h.example"
        return int(m.group(1))

    pins = {
        "OLED_SDA_PIN": _extract_int("OLED_SDA_PIN"),
        "OLED_SCL_PIN": _extract_int("OLED_SCL_PIN"),
        "I2S_BCK_PIN": _extract_int("I2S_BCK_PIN"),
        "I2S_LCK_PIN": _extract_int("I2S_LCK_PIN"),
        "I2S_DIN_PIN": _extract_int("I2S_DIN_PIN"),
        "RELAY_PIN": _extract_int("RELAY_PIN"),
    }

    assert pins["OLED_SDA_PIN"] == 5
    assert pins["OLED_SCL_PIN"] == 6
    assert pins["I2S_BCK_PIN"] == 4
    assert pins["I2S_LCK_PIN"] == 3
    assert pins["I2S_DIN_PIN"] == 1
    assert pins["RELAY_PIN"] == 7

    # All assigned GPIOs must be unique (zero conflict)
    assert len(set(pins.values())) == len(pins), f"Duplicate GPIO pins: {pins}"

    # Strapping pins (GPIO8, GPIO9) must never be used for relay or I2S
    for name in ("RELAY_PIN", "I2S_BCK_PIN", "I2S_LCK_PIN", "I2S_DIN_PIN"):
        assert pins[name] not in (8, 9), f"{name} must not use strapping pin {pins[name]}"

    assert _extract_int("RELAY_WATCHDOG_SEC") == 600
    assert _extract_int("PRE_WARM_SEC") >= 1
    assert _extract_int("COOLDOWN_SEC") >= 5


def test_firmware_safety_and_streaming_guards_present():
    relay_cpp = (FW_DIR / "src" / "relay_ctrl.cpp").read_text(encoding="utf-8")
    wav_cpp = (FW_DIR / "src" / "wav_streamer.cpp").read_text(encoding="utf-8")
    main_cpp = (FW_DIR / "src" / "main.cpp").read_text(encoding="utf-8")

    # Relay must write OFF before pinMode OUTPUT to prevent boot glitch
    write_pos = relay_cpp.find("digitalWrite(")
    mode_pos = relay_cpp.find("pinMode(")
    assert 0 <= write_pos < mode_pos, "RelayController::begin must digitalWrite OFF before pinMode OUTPUT"

    # WAV streamer must dynamically scan fmt and data chunks + flush silence
    assert '"fmt "' in wav_cpp and '"data"' in wav_cpp, "WAV parser must scan fmt and data chunks dynamically"
    assert "i2s_zero_dma_buffer" in wav_cpp or "writeSilenceMs(" in wav_cpp, "WAV streamer must flush silence to avoid pop"
    assert "x-node-token" in wav_cpp, "WAV streamer must authenticate with x-node-token"

    # Main loop must enforce emergency_stop epoch and authenticate WebSocket
    assert "x-node-token" in main_cpp
    assert "emergency_stop" in main_cpp
    assert "lastEmergencyEpoch" in main_cpp
    assert "play_now" in main_cpp
    assert "relay_manual" in main_cpp
    assert "set_volume" in main_cpp


def test_master_protocol_compatibility_for_esp32c3(monkeypatch, tmp_path):
    """Verify Master /ws/node/{id} and /api/nodes/audio/{sha256} accept ESP32-C3 messages."""
    token = "test-esp32-secret-token"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    wav_bytes = _make_mono_wav_bytes()
    sha256 = hashlib.sha256(wav_bytes).hexdigest()
    (cache_dir / f"{sha256}.wav").write_bytes(wav_bytes)

    monkeypatch.setattr(app_config, "AUDIO_CACHE_DIR", cache_dir)
    orig_load = app_config.load_runtime_config
    monkeypatch.setattr(
        app_config,
        "load_runtime_config",
        lambda: {**orig_load(), "node_token": token},
    )

    client = TestClient(api_main.app)

    # 1. Invalid token must be rejected on audio download
    r_unauth = client.get(f"/api/nodes/audio/{sha256}", headers={"x-node-token": "wrong"})
    assert r_unauth.status_code == 401

    # 2. Valid token returns WAV stream matching ESP32-C3 expectations
    r_ok = client.get(f"/api/nodes/audio/{sha256}", headers={"x-node-token": token})
    assert r_ok.status_code == 200
    assert r_ok.headers["content-type"].startswith("audio/wav")
    assert r_ok.content[:4] == b"RIFF"
    assert r_ok.content[8:12] == b"WAVE"

    # 3. WebSocket handshake, register, heartbeat exactly as ESP32-C3 sends
    node_id = "esp32-test-zone1"
    with client.websocket_connect(
        f"/ws/node/{node_id}",
        headers={"x-node-token": token},
    ) as ws:
        ws.send_json(
            {
                "event": "register",
                "name": "Zone ESP32 Test",
                "gpio_pin": "GPIO7",
                "ip": "192.168.1.77",
                "app_version": "esp32c3-1.0.0",
                "cached_hashes": [],
            }
        )
        reply_reg = ws.receive_json()
        assert reply_reg["cmd"] == "time_sync"
        assert "server_time_epoch" in reply_reg

        ws.send_json(
            {
                "event": "heartbeat",
                "state": "STANDBY",
                "relay": 0,
                "cpu_temp": 42.5,
                "disk_free_mb": 0,
                "ip": "192.168.1.77",
                "volume": 80,
            }
        )
        reply_hb = ws.receive_json()
        assert reply_hb["cmd"] == "heartbeat_ack"

    # Cleanup test node row from SQLite
    database.delete_node(node_id)
