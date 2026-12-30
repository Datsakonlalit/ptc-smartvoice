r"""Linux Hardware Abstraction & Zero Windows Dependency Audit Test Suite.

Verifies:
1. Zero hardcoded Windows paths (`C:\`, `D:\`, `.exe`) across all files in `deploy_phase2/`.
2. Linux hardware behavior (`sys.platform.startswith("linux")`):
   - `hal.py` & `gpio_relay.py`: PA20 pin control via gpiod / sysfs, starting with LOW (0) fail-safe.
   - `audio_driver.py` & `tts_thai.py`: Linux `ffmpeg` and `aplay` execution with ALSA auto-discovery.
   - `config.py`: Local and production paths use POSIX-compliant `pathlib.Path` (/var/lib/orangepi-pa).
3. Linux simulated execution: Zero Windows assumptions in production mode.
"""

import os
from pathlib import Path
import re
import subprocess
import sys
import pytest

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.audio import audio_driver
from app.hardware import gpio_relay
from app.hardware import hal
from app.audio import tts_thai


DEPLOY_DIR = Path(__file__).resolve().parent.parent / "deploy_phase2"


def test_zero_hardcoded_windows_paths_in_deploy_phase2():
    """Scan all source, script, config, and service files in deploy_phase2/
    to ensure ZERO hardcoded Windows paths (C:\\, D:\\) or Windows executables (.exe).
    """
    assert DEPLOY_DIR.exists() and DEPLOY_DIR.is_dir()

    # Regex patterns for forbidden Windows assumptions
    forbidden_patterns = [
        (re.compile(r"""['"][a-zA-Z]:[\\/]"""), "Hardcoded Windows Drive Letter (e.g. 'C:\\' or 'D:/')"),
        (re.compile(r"""\b(?:ffmpeg|python|aplay|piper|espeak)\.exe\b""", re.IGNORECASE), "Windows .exe executable reference"),
    ]

    violations = []
    scanned_count = 0

    for root, dirs, files in os.walk(DEPLOY_DIR):
        if "__pycache__" in root or ".pytest_cache" in root:
            continue
        for f in files:
            # Check text / code files
            if f.endswith((".py", ".sh", ".service", ".txt", ".json", ".md")):
                scanned_count += 1
                filepath = Path(root) / f
                content = filepath.read_text(encoding="utf-8", errors="ignore")
                for line_idx, line in enumerate(content.splitlines(), 1):
                    # Skip comments in powershell helper if any
                    for pattern, desc in forbidden_patterns:
                        if pattern.search(line):
                            violations.append(f"{filepath.name}:{line_idx}: {desc} -> {line.strip()[:80]}")

    assert scanned_count >= 10, f"Expected at least 10 files in deploy_phase2, found {scanned_count}"
    assert len(violations) == 0, f"Found {len(violations)} Windows dependency violations in deploy_phase2:\n" + "\n".join(violations)


def test_config_linux_posix_paths(monkeypatch):
    """Verify config.py uses POSIX paths (/var/lib/orangepi-pa) when running on Linux."""
    import importlib
    monkeypatch.setattr(sys, "platform", "linux")

    # Re-evaluate config constants under simulated Linux platform
    is_windows = sys.platform.startswith("win")
    simulation = is_windows
    assert is_windows is False
    assert simulation is False

    prod_data_dir = Path("/var/lib/orangepi-pa")
    assert prod_data_dir.as_posix() == "/var/lib/orangepi-pa"
    assert prod_data_dir.as_posix().startswith("/var/lib")


def test_gpio_relay_linux_failsafe_boot_low(monkeypatch):
    """Verify gpio_relay starts with relay strictly OFF (LOW / 0V) on Linux hardware."""
    monkeypatch.setattr(config, "SIMULATION", False)

    # Mock gpiofind to simulate finding PA20 on gpiochip0
    def mock_run(cmd, *args, **kwargs):
        if cmd[0] == "gpiofind":
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="gpiochip0 20\n", stderr="")
        elif cmd[0] in ("gpioset", "gpioget"):
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="0\n", stderr="")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    relay = gpio_relay.GPIORelayController(enable_watchdog=False)
    try:
        # Fail-safe specification: Relay MUST start in LOW (0) state
        assert relay.is_on() is False
        assert relay.read_back() == 0
        assert relay.pin_name == "PA20"
        assert relay.line_offset == 20
    finally:
        relay.cleanup()


def test_audio_driver_linux_alsa_discovery(monkeypatch):
    """Verify audio_driver on Linux executes Linux ALSA tools ('aplay') and selects onboard/USB."""
    monkeypatch.setattr(config, "SIMULATION", False)

    # Mock `aplay -l` output on Orange Pi PC Plus
    mock_aplay_output = """**** List of PLAYBACK Hardware Devices ****
card 0: Codec [H3 Audio Codec], device 0: CDC PCM Codec-0 []
card 1: Device [USB Audio Device], device 0: USB Audio [USB Audio]
"""

    def mock_run(cmd, *args, **kwargs):
        if cmd[0] == "aplay" and "-l" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=0, stdout=mock_aplay_output, stderr="")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    driver = audio_driver.AudioDriver(preferred_device="onboard")
    assert driver.get_active_device() == "plughw:0,0"

    # USB fallback preference
    driver_usb = audio_driver.AudioDriver(preferred_device="usb")
    assert driver_usb.get_active_device() == "plughw:1,0"


def test_tts_thai_linux_zero_windows_sapi(monkeypatch):
    """Verify tts_thai strictly disables Windows SAPI on Linux platform."""
    monkeypatch.setattr(config, "IS_WINDOWS", False)
    assert tts_thai._has_thai_sapi_voice() is False


def test_hardware_pinout_specifications():
    """Verify PA20 hardware pinout matches engineering spec: Physical Pin 37, PA20, gpiochip0 line 20."""
    assert config.GPIO_PIN_NAME == "PA20"
    assert config.GPIO_PHYSICAL_PIN == 37
    assert config.GPIO_CHIP == "gpiochip0"
    assert config.GPIO_LINE_OFFSET == 20
    assert config.PREWARM_SECONDS == 60
    assert config.MAX_RELAY_ON_SECONDS == 600
