"""Tests for PA20/PA6 GPIO Relay integration, gpio-ctrl readback, Auto-Off timer, and Auto Pre-warm."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core import config
from app.db import database
from app.hardware.gpio_relay import GPIORelayController
from app.hardware.hardware_monitor import HardwareMonitor


def test_default_pin_profile_is_pa20_pin37():
    assert config.GPIO_PIN_NAME == "PA20"
    assert config.GPIO_PHYSICAL_PIN == 37
    assert config.GPIO_LINE_OFFSET == 20
    assert "PA20" in config.GPIO_PROFILES
    assert "PA6" in config.GPIO_PROFILES

    relay = GPIORelayController(enable_watchdog=False)
    assert relay.pin_name == "PA20"
    assert relay.physical_pin == 37
    assert relay.line_offset == 20
    assert relay._sysfs_pin_num == 20


def test_switch_pin_profile_turns_off_previous_pin_first():
    relay = GPIORelayController(enable_watchdog=False)
    relay.turn_on()
    assert relay.is_on() is True

    profile = relay.set_pin_profile("PA6")
    assert profile["pin_name"] == "PA6"
    assert profile["physical_pin"] == 7
    assert profile["line_offset"] == 6
    assert relay.pin_name == "PA6"
    assert relay._sysfs_pin_num == 6
    # Must safely turn off when switching pins
    assert relay.is_on() is False


def test_readback_status_and_gpio_ctrl_parsing():
    relay = GPIORelayController(enable_watchdog=False)
    relay.turn_on()
    rb = relay.readback_status()
    assert rb["ok"] is True
    assert rb["pin"] == "PA20"
    assert rb["physical_pin"] == 37
    assert rb["value"] == 1
    assert rb["state"] == "ON"

    sample_json = json.dumps({
        "pa20": {"pin": "port.PA20", "physical_pin": 37, "mode": "OUT", "value": 1, "state": "ON"},
        "pa12": {"pin": "port.PA12", "physical_pin": 3, "mode": "IN", "value": 0, "pressed": True},
    })
    parsed = relay._parse_gpio_ctrl_json(sample_json)
    assert parsed["ok"] is True
    assert parsed["value"] == 1
    assert parsed["state"] == "ON"
    assert parsed["pa12_pressed"] is True


def test_hardware_monitor_uses_active_relay_profile():
    relay = GPIORelayController(enable_watchdog=False)
    with patch("app.hardware.hardware_monitor.gpio_relay.get_relay", return_value=relay):
        mon = HardwareMonitor()
        relay.turn_on()
        st = mon.get_relay_status()
        assert st["pin"] == "PA20"
        assert st["physical_pin"] == 37
        assert st["expected"] == "ON"
        assert st["actual"] == "ON"
        assert st["match"] is True


def test_auto_off_timer_turns_off_and_can_be_cancelled():
    relay = GPIORelayController(enable_watchdog=False)
    relay.turn_on()
    relay.start_auto_off_timer(1)
    assert relay.get_auto_off_remaining() > 0
    time.sleep(1.25)
    assert relay.is_on() is False
    assert relay.get_auto_off_remaining() == 0

    relay.turn_on()
    relay.start_auto_off_timer(5)
    relay.cancel_auto_off_timer()
    assert relay.get_auto_off_remaining() == 0
    assert relay.is_on() is True
    relay.turn_off()


def test_api_settings_relay_pin_and_manual_auto_off():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_db = Path(tmpdir) / "relay_api_test.db"
        orig_db = config.DB_PATH
        config.DB_PATH = tmp_db
        database.init_db(tmp_db)
        try:
            from app.api.main import app
            with TestClient(app) as client:
                # 1. Update settings to PA6 then back to PA20
                r1 = client.post("/api/system/settings", json={"relay_pin": "PA6", "prewarm_seconds": 30})
                assert r1.status_code == 200
                assert r1.json()["relay_pin"] == "PA6"

                r2 = client.post("/api/system/settings", json={"relay_pin": "PA20", "prewarm_seconds": 45})
                assert r2.status_code == 200
                assert r2.json()["relay_pin"] == "PA20"

                # 2. Manual ON with auto_off_seconds
                r_on = client.post("/api/relay/manual", json={"state": True, "auto_off_seconds": 120})
                assert r_on.status_code == 200
                data_on = r_on.json()
                assert data_on["relay_state"] == "ON"
                assert data_on["readback"]["pin"] == "PA20"
                assert data_on["readback"]["physical_pin"] == 37
                assert data_on["auto_off_remaining"] > 0

                # 3. Manual OFF cancels timer
                r_off = client.post("/api/relay/manual", json={"state": False})
                assert r_off.status_code == 200
                data_off = r_off.json()
                assert data_off["relay_state"] == "OFF"
                assert data_off["auto_off_remaining"] == 0

                # 4. Chrome DevTools automatic probe should not 404
                r_cdp = client.get("/.well-known/appspecific/com.chrome.devtools.json")
                assert r_cdp.status_code in (200, 204)
        finally:
            config.DB_PATH = orig_db
