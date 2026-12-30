import os
import sys
import time
from datetime import datetime, timedelta
import wave
import pytest

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db.database import init_db, get_audit_logs
from app.hardware import gpio_relay
from app.hardware import rtc_time
from app.audio import audio_driver


@pytest.fixture(autouse=True)
def setup_test_db(tmp_path, monkeypatch):
    """Set up an isolated test database for each test run."""
    test_db = tmp_path / "test_hal.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)

    init_db(test_db)
    yield test_db


def test_gpio_relay_basic_control():
    """Verify relay initialization, turn_on, turn_off, and read_back operations."""
    relay = gpio_relay.GPIORelayController(enable_watchdog=False)

    # Initial state must be LOW (0)
    assert relay.read_back() == 0
    assert relay.is_on() is False

    # Turn ON
    assert relay.turn_on() is True
    assert relay.read_back() == 1
    assert relay.is_on() is True

    # Turn OFF
    assert relay.turn_off() is True
    assert relay.read_back() == 0
    assert relay.is_on() is False

    relay.cleanup()


def test_gpio_relay_safety_watchdog(setup_test_db):
    """Verify Safety Watchdog thread automatically cuts power when ON exceeds timeout."""
    # Configure relay with short timeout of 0.6s and 0.1s interval for rapid testing
    relay = gpio_relay.GPIORelayController(
        max_on_seconds=0.6,
        watchdog_interval=0.1,
        enable_watchdog=True,
        db_path=setup_test_db,
    )

    try:
        relay.turn_on()
        assert relay.read_back() == 1

        # Wait for watchdog to trigger cut-off (timeout 0.6s + wait up to 2.5s)
        triggered = relay.watchdog_triggered.wait(timeout=2.5)
        assert triggered is True

        # Watchdog must have forced relay to LOW
        assert relay.read_back() == 0
        assert relay.is_on() is False

        # Verify audit log recorded the emergency safety cutoff
        logs = get_audit_logs(db_path=setup_test_db)
        safety_logs = [l for l in logs if "WATCHDOG" in l["actor"].upper() or "TIMEOUT" in l["action"].upper()]
        assert len(safety_logs) > 0
        assert "TIMEOUT" in safety_logs[0]["action"].upper() or "AUTO_CUT" in safety_logs[0]["action"].upper()
    finally:
        relay.cleanup()


def test_rtc_time_reading():
    """Verify RTC time reader returns consistent system and RTC timestamps."""
    info = rtc_time.get_rtc_info()
    assert isinstance(info, dict)
    assert "system_time" in info
    assert "rtc_time" in info
    assert "status" in info
    assert "diff_seconds" in info

    if config.SIMULATION:
        assert "SIMULATED" in info["status"]

    # Difference should be negligible (less than 3 seconds)
    assert abs(info["diff_seconds"]) < 3.0


def test_audio_driver_zero_pcm_generation_and_playback(tmp_path):
    """Verify Zero-PCM silence WAV generation and audio playback/stop operations."""
    driver = audio_driver.AudioDriver()

    # 1. Test Zero-PCM generation
    zero_wav = tmp_path / "test_zero.wav"
    audio_driver.generate_zero_pcm_wav(zero_wav, duration=0.5)
    assert zero_wav.exists()

    # Verify WAV header specifications (16-bit, 44.1kHz, mono, zero content)
    with wave.open(str(zero_wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2  # 16-bit
        assert wf.getframerate() == 44100
        frames = wf.readframes(wf.getnframes())
        assert set(frames) == {0}  # All bytes zero

    # 2. Test play_zero_pcm_warm (non-blocking)
    assert driver.play_zero_pcm_warm(duration=0.5) is True

    # 3. Test stop_audio (Emergency Stop)
    stopped = driver.stop_audio()
    assert stopped is True
    assert driver.is_playing() is False
