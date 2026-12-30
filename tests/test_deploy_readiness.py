"""PTC SmartVoice - Deploy Phase 2 Readiness Test Suite.

Verifies:
1. All 5 Phase 2 deployment files exist and are non-empty.
2. setup_orangepi.sh uses strict Linux LF line endings (zero carriage returns) to prevent /bin/bash^M errors.
3. Static assets (hero_banner.png and ptc_logo.png) exist, are valid PNGs, and are integrated in static/index.html.
4. requirements_orangepi.txt contains only production runtime packages (no desktop test bloat like pytest/playwright).
5. Cross-platform path safety: No hardcoded Windows drive letters in core Python code.
6. Systemd unit service configuration syntax and restart policies.
7. hw_check.py functions and push_to_board.ps1 parameters.
"""

from pathlib import Path
import re
import sys
import pytest

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

DEPLOY_DIR = PROJECT_ROOT / "deploy_phase2"
STATIC_DIR = PROJECT_ROOT / "static"


def test_deploy_phase2_all_files_exist_and_non_empty():
    """Verify all 5 required Phase 2 deployment files exist with valid size."""
    expected_files = [
        "requirements_orangepi.txt",
        "setup_orangepi.sh",
        "ptc-smartvoice.service",
        "hw_check.py",
        "push_to_board.ps1",
    ]
    assert DEPLOY_DIR.exists(), f"Directory {DEPLOY_DIR} does not exist"

    for fname in expected_files:
        fpath = DEPLOY_DIR / fname
        assert fpath.exists(), f"Missing required file: {fname}"
        assert fpath.stat().st_size > 0, f"File {fname} is empty"


def test_setup_orangepi_sh_strict_lf_line_endings():
    """Verify setup_orangepi.sh has strict Linux LF endings (no \r / ^M) and valid shebang."""
    script_path = DEPLOY_DIR / "setup_orangepi.sh"
    raw_bytes = script_path.read_bytes()

    # Must contain NO carriage returns
    assert b"\r" not in raw_bytes, "setup_orangepi.sh contains Windows CRLF line endings (\\r), which causes /bin/bash^M on Linux!"

    # Must start with #!/bin/bash
    assert raw_bytes.startswith(b"#!/bin/bash"), "setup_orangepi.sh must have #!/bin/bash shebang"

    text = raw_bytes.decode("utf-8")
    # Verify core installation commands
    assert "apt-get update" in text
    assert "apt-get install" in text
    assert "timedatectl set-timezone Asia/Bangkok" in text
    assert "audio,gpio" in text
    assert "ptc-smartvoice.service" in text
    assert "/var/lib/orangepi-pa" in text
    assert "SystemMaxUse=100M" in text, "setup_orangepi.sh must configure systemd-journald SystemMaxUse=100M to protect eMMC"


def test_static_assets_readiness():
    """Verify static/hero_banner.png and static/ptc_logo.png exist and are valid PNGs."""
    png_header = b"\x89PNG\r\n\x1a\n"

    # 1. hero_banner.png
    hero_path = STATIC_DIR / "hero_banner.png"
    assert hero_path.exists(), "static/hero_banner.png missing"
    assert hero_path.stat().st_size > 50000, "hero_banner.png is too small"
    with open(hero_path, "rb") as f:
        assert f.read(8) == png_header, "hero_banner.png has invalid PNG header"

    # 2. ptc_logo.png
    logo_path = STATIC_DIR / "ptc_logo.png"
    assert logo_path.exists(), "static/ptc_logo.png missing"
    assert logo_path.stat().st_size > 10000, "ptc_logo.png is too small"
    with open(logo_path, "rb") as f:
        assert f.read(8) == png_header, "ptc_logo.png has invalid PNG header"

    # 3. index.html references
    index_path = STATIC_DIR.parent / "tests" / "_built" / "index.html"
    assert index_path.exists(), "static/index.html missing"
    index_content = index_path.read_text(encoding="utf-8")
    assert "hero_banner.png" in index_content, "index.html must reference hero_banner.png"
    assert "ptc_logo.png" in index_content, "index.html must reference ptc_logo.png fallback"


def test_requirements_orangepi_optimized_for_arm():
    """Verify requirements_orangepi.txt excludes desktop test bloat."""
    req_path = DEPLOY_DIR / "requirements_orangepi.txt"
    content = req_path.read_text(encoding="utf-8")
    lines = [line.strip().lower() for line in content.splitlines() if line.strip() and not line.startswith("#")]

    # Core runtime dependencies must be present
    req_text = " ".join(lines)
    assert "fastapi" in req_text
    assert "uvicorn" in req_text
    assert "websockets" in req_text
    assert "apscheduler" in req_text
    assert "edge-tts" in req_text
    assert "gtts" in req_text
    assert "pydantic" in req_text

    # Desktop test frameworks must NOT be present
    assert "playwright" not in req_text, "playwright must not be in requirements_orangepi.txt"
    assert "pytest" not in req_text, "pytest must not be in requirements_orangepi.txt"


def test_cross_platform_path_safety():
    """Verify core Python files do not contain hardcoded Windows drive letters."""
    core_files = [
        "main.py",
        "app/api/main.py",
        "app/db/database.py",
        "app/scheduler/scheduler_engine.py",
        "app/audio/tts_thai.py",
        "app/hardware/gpio_relay.py",
        "app/audio/audio_driver.py",
        "app/core/config.py",
    ]

    drive_pattern = re.compile(r'["\'][a-zA-Z]:[\\/]')

    for fname in core_files:
        fpath = PROJECT_ROOT / fname
        assert fpath.exists(), f"File {fname} missing"
        text = fpath.read_text(encoding="utf-8")
        matches = drive_pattern.findall(text)
        assert len(matches) == 0, f"Found hardcoded Windows drive path in {fname}: {matches}"

    # Verify config paths are Path objects
    from app.core import config
    assert isinstance(config.DB_PATH, Path)
    assert isinstance(config.AUDIO_CACHE_DIR, Path)


def test_systemd_service_configuration():
    """Verify systemd service unit file has correct directives."""
    service_path = DEPLOY_DIR / "ptc-smartvoice.service"
    content = service_path.read_text(encoding="utf-8")

    assert "[Unit]" in content
    assert "[Service]" in content
    assert "[Install]" in content
    assert "Restart=always" in content
    assert "RestartSec=3" in content
    assert "uvicorn main:app --host 0.0.0.0 --port 8000" in content
    assert "WantedBy=multi-user.target" in content


def test_hw_check_module_functions():
    """Verify deploy_phase2.hw_check imports cleanly and defines required test routines."""
    import deploy_phase2.hw_check as hw

    assert callable(hw.test_relay_pa6)
    assert callable(hw.test_audio_output)
    assert callable(hw.check_system_and_time)
    assert callable(hw.interactive_menu)


def test_push_to_board_ps1_configuration():
    """Verify push_to_board.ps1 has correct default IP and user parameters."""
    ps1_path = DEPLOY_DIR / "push_to_board.ps1"
    content = ps1_path.read_text(encoding="utf-8")

    assert '192.168.100.168' in content
    assert 'orangepi' in content
    assert 'ptc-smartvoice' in content
    assert 'scp' in content


def test_scheduler_daily_audio_cache_cleanup_and_safeguards(tmp_path):
    """Verify SchedulerEngine.daily_audio_cache_cleanup purges files >90 days
    while strictly preserving chime files and active schedule audio files.
    """
    import os
    import time
    from app.scheduler.scheduler_engine import SchedulerEngine
    from app.db.database import init_db, create_schedule

    # 1. Setup isolated db and audio cache directory
    test_db = tmp_path / "test_pa.db"
    init_db(test_db)
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir = cache_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    now = time.time()
    old_time = now - (95 * 86400)  # 95 days ago (> 90 days)
    recent_time = now - (10 * 86400) # 10 days ago (< 90 days)

    # 2. Populate test audio files:
    # a. Chime file (old, must be preserved)
    chime_file = cache_dir / "chime_intro.wav"
    chime_file.write_bytes(b"RIFF dummy chime audio data" * 50)
    os.utime(chime_file, (old_time, old_time))

    # b. Active schedule audio file (old, must be preserved)
    active_wav = cache_dir / "announcement_active.wav"
    active_wav.write_bytes(b"RIFF dummy active speech audio" * 50)
    os.utime(active_wav, (old_time, old_time))

    # Register active schedule pointing to active_wav
    create_schedule(
        title="Active Schedule",
        message="Active announcement text",
        scheduled_time="2026-11-20T08:00:00",
        audio_path=str(active_wav),
        is_enabled=1,
        skip_guard=True,
        db_path=test_db,
    )

    # c. Inactive / deleted schedule audio file (old, must be deleted)
    inactive_wav = cache_dir / "announcement_old_orphaned.wav"
    inactive_wav.write_bytes(b"RIFF dummy inactive speech audio" * 50)
    os.utime(inactive_wav, (old_time, old_time))

    # d. Old chunk cache file (old > 90 days, must be deleted)
    old_chunk = chunks_dir / "chunk_old_hash12345.wav"
    old_chunk.write_bytes(b"RIFF dummy old chunk speech" * 50)
    os.utime(old_chunk, (old_time, old_time))

    # e. Recent chunk cache file (< 90 days, must be preserved)
    recent_chunk = chunks_dir / "chunk_recent_hash67890.wav"
    recent_chunk.write_bytes(b"RIFF dummy recent chunk speech" * 50)
    os.utime(recent_chunk, (recent_time, recent_time))

    # 3. Instantiate SchedulerEngine with test db
    engine = SchedulerEngine(db_path=test_db)
    assert hasattr(engine, "daily_audio_cache_cleanup"), "SchedulerEngine must define daily_audio_cache_cleanup"

    # 4. Execute cleanup
    deleted_count = engine.daily_audio_cache_cleanup(max_idle_days=90, cache_dir=cache_dir)

    # 5. Assertions
    assert deleted_count == 2, f"Expected 2 deleted files, but got {deleted_count}"
    assert chime_file.exists(), "Chime file must NOT be deleted even if > 90 days"
    assert active_wav.exists(), "Active schedule audio must NOT be deleted even if > 90 days"
    assert recent_chunk.exists(), "Recent cache file (< 90 days) must NOT be deleted"
    assert not inactive_wav.exists(), "Orphaned audio file > 90 days must be deleted"
    assert not old_chunk.exists(), "Old chunk file > 90 days must be deleted"

