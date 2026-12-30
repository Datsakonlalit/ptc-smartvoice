"""Audit tests for Task 3: Systemd Service, Installer Script, and Requirements.

Verifies:
1. deploy_phase2/requirements.txt:
   - Contains all required packages (fastapi, uvicorn[standard], python-multipart, edge-tts, aiosqlite, pydantic, etc.).
   - Contains zero Windows-only packages.
2. deploy_phase2/ptc-smartvoice.service:
   - Configures Uvicorn with --host 0.0.0.0 --port 8000.
   - Settings: Restart=always, RestartSec=3, StartLimitIntervalSec=0.
   - Dependencies: After=network-online.target sound.target time-sync.target, Wants=network-online.target time-sync.target.
3. deploy_phase2/install_service.sh:
   - Installs system packages: python3, python3-venv, python3-pip, ffmpeg, alsa-utils, gpiod via apt-get.
   - Creates Python venv and installs requirements.txt.
   - Configures hardware groups (audio, gpio, dialout) and udev rules for GPIO and sound.
   - Seeds initial chime files into audio_cache.
   - Enables and restarts ptc-smartvoice.service.
"""

from pathlib import Path
import pytest

BASE_DIR = Path(__file__).resolve().parent.parent


def test_requirements_file_audit():
    """Verify requirements.txt in both root and deploy_phase2 has all necessary packages and no Windows-only packages."""
    for req_path in (BASE_DIR / "requirements.txt", BASE_DIR / "deploy_phase2" / "requirements.txt"):
        assert req_path.exists(), f"Missing {req_path}"
        content = req_path.read_text(encoding="utf-8")
        packages = [line.strip().lower() for line in content.splitlines() if line.strip() and not line.startswith("#")]

        # Required packages
        pkg_names = [p.split(">=")[0].split("==")[0].split("<")[0].split("[")[0].strip() for p in packages]
        expected_pkgs = ["fastapi", "uvicorn", "python-multipart", "websockets", "apscheduler", "edge-tts", "pydantic", "aiosqlite"]
        for exp in expected_pkgs:
            assert exp in pkg_names, f"Package {exp} missing from {req_path}"

        # Zero Windows-only packages
        forbidden_windows = ["pywin32", "pypiwin32", "windows-curses", "win10toast", "winsound", "wmi"]
        for f in forbidden_windows:
            assert f not in pkg_names, f"Forbidden Windows package {f} found in {req_path}"


def test_systemd_service_file_audit():
    """Verify ptc-smartvoice.service configuration according to specifications."""
    service_path = BASE_DIR / "deploy_phase2" / "ptc-smartvoice.service"
    assert service_path.exists(), "deploy_phase2/ptc-smartvoice.service not found"
    content = service_path.read_text(encoding="utf-8")

    assert "--host 0.0.0.0 --port 8000" in content, "Uvicorn must bind to --host 0.0.0.0 --port 8000"
    assert "Restart=always" in content, "Must have Restart=always"
    assert "RestartSec=3" in content, "Must have RestartSec=3"
    assert "StartLimitIntervalSec=0" in content, "Must have StartLimitIntervalSec=0"
    assert "After=network-online.target sound.target time-sync.target" in content, "Dependencies missing"
    assert "Wants=network-online.target time-sync.target" in content, "Wants dependencies missing"
    assert "LimitNOFILE=65536" in content, "Resource limit LimitNOFILE=65536 recommended"


def test_install_service_script_audit():
    """Verify deploy_phase2/install_service.sh installs all prerequisites and configures service."""
    script_path = BASE_DIR / "deploy_phase2" / "install_service.sh"
    assert script_path.exists(), "deploy_phase2/install_service.sh not found"
    content = script_path.read_text(encoding="utf-8")

    # System packages check
    for pkg in ["python3", "python3-venv", "python3-pip", "ffmpeg", "alsa-utils", "gpiod"]:
        assert pkg in content, f"System package {pkg} missing from install_service.sh"

    # Virtual environment & pip requirements
    assert "python3 -m venv" in content, "Must create python venv"
    assert "pip" in content and "install" in content and "requirements.txt" in content, "Must install requirements.txt"

    # Hardware groups & udev rules
    for grp in ["audio", "gpio", "dialout"]:
        assert grp in content, f"Group {grp} must be configured in install_service.sh"
    assert "99-orangepi-pa.rules" in content, "Must install udev rules for GPIO and sound"
    assert "udevadm control --reload-rules" in content, "Must reload udev rules"

    # Chime seeding
    assert "chime_intro.wav" in content, "Must copy chime_intro.wav to cache"
    assert "chime_outro.wav" in content, "Must copy chime_outro.wav to cache"

    # Systemd enable & restart
    assert "systemctl enable ptc-smartvoice.service" in content, "Must enable systemd service"
    assert "systemctl restart ptc-smartvoice.service" in content or "systemctl start ptc-smartvoice.service" in content
