import asyncio
import hashlib
import io
import struct
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import tts_thai
from app.core import config as app_config
from app.db import database
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState
from tools import master_manager_core as core

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_wav_bytes(sample_rate: int = 44100, channels: int = 2, frames: int = 4410) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        samples = [1000, -1000] * ((frames * channels) // 2)
        if len(samples) < frames * channels:
            samples.append(0)
        wf.writeframes(struct.pack("<" + "h" * len(samples), *samples))
    return buf.getvalue()


def test_runtime_config_defaults_backward_compatible(monkeypatch):
    for key in ("DISPATCH_ONLY", "TTS_MAX_CONCURRENCY", "NODE_AUDIO_SAMPLE_RATE"):
        monkeypatch.delenv(key, raising=False)
    cfg = app_config.load_runtime_config(env_path=None)
    assert cfg["dispatch_only"] is False
    assert cfg["tts_max_concurrency"] == 4
    assert cfg["node_audio_sample_rate"] == 0


def test_runtime_config_reads_master_lite_env_and_clamps(monkeypatch, tmp_path):
    for key in ("DISPATCH_ONLY", "TTS_MAX_CONCURRENCY", "NODE_AUDIO_SAMPLE_RATE"):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DISPATCH_ONLY=true\nTTS_MAX_CONCURRENCY=1\nNODE_AUDIO_SAMPLE_RATE=22050\n",
        encoding="utf-8",
    )
    cfg = app_config.load_runtime_config(env_path=env_file)
    assert cfg["dispatch_only"] is True
    assert cfg["tts_max_concurrency"] == 1
    assert cfg["node_audio_sample_rate"] == 22050

    # Clamp bounds & invalid values
    monkeypatch.setenv("TTS_MAX_CONCURRENCY", "0")
    monkeypatch.setenv("NODE_AUDIO_SAMPLE_RATE", "12345")
    cfg2 = app_config.load_runtime_config(env_path=env_file)
    assert cfg2["tts_max_concurrency"] == 1
    assert cfg2["node_audio_sample_rate"] == 0

    monkeypatch.setenv("TTS_MAX_CONCURRENCY", "99")
    monkeypatch.setenv("NODE_AUDIO_SAMPLE_RATE", "16000")
    cfg3 = app_config.load_runtime_config(env_path=env_file)
    assert cfg3["tts_max_concurrency"] == 8
    assert cfg3["node_audio_sample_rate"] == 16000

    monkeypatch.setenv("TTS_MAX_CONCURRENCY", "not-an-int")
    cfg4 = app_config.load_runtime_config(env_path=env_file)
    assert cfg4["tts_max_concurrency"] == 4


def test_edge_tts_respects_tts_max_concurrency_from_config(monkeypatch, tmp_path):
    orig_load = app_config.load_runtime_config
    monkeypatch.setattr(
        app_config,
        "load_runtime_config",
        lambda *a, **kw: {**orig_load(env_path=None), "tts_max_concurrency": 1},
    )

    monkeypatch.setattr(
        tts_thai,
        "prepare_tts_chunks",
        lambda text, max_chars=450: [("text", "chunk1"), ("text", "chunk2"), ("text", "chunk3")],
    )

    active = 0
    max_active = 0

    async def fake_single(val_clean, voice_name, rate_str, seg_wav, pitch_str):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.03)
        seg_wav.write_bytes(_make_wav_bytes(sample_rate=22050, channels=1, frames=2205))
        active -= 1
        return True, False

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts_single", fake_single)
    monkeypatch.setattr(
        tts_thai,
        "assemble_audio_sequence",
        lambda parts, out_wav, **kw: (out_wav.write_bytes(_make_wav_bytes(22050, 1, 2205)) or True),
    )

    out_wav = tmp_path / "out.wav"
    ok = asyncio.run(tts_thai._synthesize_edge_tts("a b c", "th-TH-PremwadeeNeural", "+0%", out_wav))
    assert ok is True
    assert max_active == 1


def test_node_audio_endpoint_resamples_22050_mono_and_caches(monkeypatch, tmp_path):
    token = "test-lite-token"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    raw_wav = _make_wav_bytes(sample_rate=44100, channels=2, frames=4410)
    sha256 = hashlib.sha256(raw_wav).hexdigest()
    (cache_dir / f"{sha256}.wav").write_bytes(raw_wav)

    monkeypatch.setattr(app_config, "AUDIO_CACHE_DIR", cache_dir)
    orig_load = app_config.load_runtime_config
    monkeypatch.setattr(
        app_config,
        "load_runtime_config",
        lambda *a, **kw: {
            **orig_load(env_path=None),
            "node_token": token,
            "node_audio_sample_rate": 22050,
        },
    )

    client = TestClient(api_main.app)

    # First call lazily resamples to 22050Hz Mono and caches
    resp1 = client.get(f"/api/nodes/audio/{sha256}", headers={"x-node-token": token})
    assert resp1.status_code == 200
    assert resp1.headers["content-type"].startswith("audio/wav")

    with wave.open(io.BytesIO(resp1.content), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 22050

    cached_resampled = cache_dir / f"{sha256}_22050.wav"
    assert cached_resampled.is_file()

    # Second call must serve from cache without running ffmpeg again
    import subprocess as _sp

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("ffmpeg should not be invoked when resampled WAV is already cached")

    monkeypatch.setattr(_sp, "run", _fail_if_called)
    resp2 = client.get(f"/api/nodes/audio/{sha256}", headers={"x-node-token": token})
    assert resp2.status_code == 200
    assert resp2.content == resp1.content

    # Explicit ?sr=0 returns original 44100Hz Stereo WAV
    resp_orig = client.get(f"/api/nodes/audio/{sha256}?sr=0", headers={"x-node-token": token})
    assert resp_orig.status_code == 200
    with wave.open(io.BytesIO(resp_orig.content), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 44100


def test_scheduler_engine_dispatch_only_skips_local_hardware(monkeypatch, tmp_path):
    db_path = tmp_path / "test_lite.db"
    database.init_db(db_path=db_path)

    wav_path = tmp_path / "sample.wav"
    wav_path.write_bytes(_make_wav_bytes(sample_rate=22050, channels=1, frames=2205))

    relay = MagicMock()
    relay.is_on.return_value = False
    relay.read_back.return_value = 0

    audio_drv = MagicMock()
    audio_drv.is_playing.return_value = False

    dispatched: list[tuple[str, dict]] = []

    async def _fake_dispatcher(path: str, sched: dict):
        dispatched.append((path, sched))
        return {"esp32-zone-1": True}

    engine = SchedulerEngine(
        relay=relay,
        audio_driver=audio_drv,
        db_path=db_path,
        prewarm_seconds=5.0,
        dac_wake_seconds=0.1,
        cooldown_seconds=5.0,
        dispatch_only=True,
    )
    engine.set_broadcast_dispatcher(_fake_dispatcher)

    sched = {
        "id": 42,
        "title": "Test Dispatch Only",
        "message": "ทดสอบโหมดส่งต่อ",
        "audio_path": str(wav_path),
        "audio_duration": 0.1,
        "repeat_pattern": "daily",
    }

    async def _run():
        await engine._execute_job_pipeline(sched, skip_prewarm=False)
        engine.shutdown()

    asyncio.run(_run())

    relay.turn_on.assert_not_called()
    relay.turn_off.assert_not_called()
    audio_drv.play_zero_pcm_warm.assert_not_called()
    audio_drv.play_wav.assert_not_called()
    assert len(dispatched) == 1
    assert dispatched[0][0] == str(wav_path)
    assert engine.current_state == SystemState.STANDBY


def test_ssh_configure_wifi_always_on_blocks_protected_board_and_builds_safe_script(monkeypatch):
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_configure_wifi_always_on(
            host="192.168.100.254",
            username="root",
            password="pw",
            ssid="MyWiFi",
            wifi_password="secret",
        )

    with pytest.raises(ValueError):
        core.ssh_configure_wifi_always_on(
            host="192.168.1.50",
            username="root",
            password="pw",
            ssid="MyWiFi",
            wifi_password="secret",
            iface="wlan0; rm -rf /",
        )

    captured_cmds: list[str] = []
    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    def _fake_exec(client, cmd, timeout=60.0):
        captured_cmds.append(cmd)
        return 0, "WIFI_ALWAYS_ON_OK", ""

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec)

    res = core.ssh_configure_wifi_always_on(
        host="192.168.1.50",
        username="root",
        password="pw",
        ssid="PTC's WiFi",
        wifi_password="p@ss word",
        iface="wlan0",
    )
    assert res["ok"] is True
    assert captured_cmds
    cmd = captured_cmds[0]
    assert "wifi.powersave = 2" in cmd
    assert "ptc-wifi-watchdog.timer" in cmd
    assert "30s" in cmd
    assert "autoconnect yes" in cmd
    assert "hostapd" in cmd
    fake_client.close.assert_called_once()


def test_ssh_setup_master_orangepi_lite_uploads_and_runs_installer(monkeypatch):
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_setup_master_orangepi_lite(
            base_dir=REPO_ROOT,
            host="192.168.100.254",
            username="root",
            password="pw",
            node_token="tok123",
        )

    fake_sftp = MagicMock()
    fake_client = MagicMock()
    fake_client.open_sftp.return_value = fake_sftp
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    captured_cmds: list[str] = []

    def _fake_exec(client, cmd, timeout=60.0):
        captured_cmds.append(cmd)
        return 0, "MASTER_LITE_OK\nFUNNEL_URL=https://ptc-master-lite.ts.net\n", ""

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec)

    res = core.ssh_setup_master_orangepi_lite(
        base_dir=REPO_ROOT,
        host="192.168.1.88",
        username="root",
        password="pw",
        node_token="tok-abc-123",
        wifi_ssid="SchoolWiFi",
        wifi_password="wifi-pass",
        ts_authkey="tskey-auth-xyz",
    )
    assert res["ok"] is True
    assert res["funnel_url"] == "https://ptc-master-lite.ts.net"
    assert fake_sftp.put.call_count >= 1
    combined = "\n".join(captured_cmds)
    assert "install_master_lite.sh" in combined
    assert "--token" in combined
    assert "--wifi-ssid" in combined
    assert "--ts-authkey" in combined
    fake_client.close.assert_called_once()


def test_install_master_lite_script_contains_required_components():
    script_path = REPO_ROOT / "setup" / "master-orangepi-lite" / "install_master_lite.sh"
    assert script_path.is_file(), "install_master_lite.sh must exist"
    raw = script_path.read_bytes()
    assert b"\r\n" not in raw, "install_master_lite.sh must use LF line endings"
    text = raw.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    for token in (
        "ptc-zram.service",
        "256",
        "wifi.powersave = 2",
        "ptc-wifi-watchdog.sh",
        "ptc-wifi-watchdog.timer",
        "30s",
        "DISPATCH_ONLY=true",
        "TTS_MAX_CONCURRENCY=1",
        'SAMPLE_RATE="22050"',
        "NODE_AUDIO_SAMPLE_RATE=${SAMPLE_RATE}",
        "ptc-smartvoice-master.service",
        "WantedBy=multi-user.target",
        "tailscale funnel",
    ):
        assert token in text, f"Missing expected token in install_master_lite.sh: {token}"


def test_esp32_config_example_documents_tailscale_funnel():
    cfg_path = REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "config.h.example"
    text = cfg_path.read_text(encoding="utf-8")
    assert "Tailscale Funnel" in text
    assert ".ts.net" in text
    assert "443" in text
    assert "MASTER_USE_TLS = true" in text


def test_master_desktop_gui_exposes_lite_and_wifi_handlers():
    from tools import master_desktop_gui

    assert hasattr(master_desktop_gui.SmartVoiceDesktopSetupApp, "_ssh_configure_wifi_always_on")
    assert hasattr(master_desktop_gui.SmartVoiceDesktopSetupApp, "_ssh_setup_master_lite")


def test_requirements_master_lite_excludes_heavy_armv7_packages():
    req_path = REPO_ROOT / "requirements-master-lite.txt"
    assert req_path.is_file(), "requirements-master-lite.txt must exist"
    lines = [
        ln.strip().lower()
        for ln in req_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    joined = "\n".join(lines)
    for needed in ("fastapi", "uvicorn", "websockets", "python-multipart", "apscheduler", "edge-tts", "gtts", "pydantic"):
        assert needed in joined, f"Missing required package: {needed}"
    for forbidden in ("piper-tts", "onnxruntime", "paramiko", "scp", "pytest", "uvicorn[standard]"):
        assert forbidden not in joined, f"Heavy/unneeded package must not be in lite requirements: {forbidden}"


def test_install_master_lite_script_armbian_and_migration_hardening():
    script_path = REPO_ROOT / "setup" / "master-orangepi-lite" / "install_master_lite.sh"
    text = script_path.read_text(encoding="utf-8")
    # Board-neutral default hostname for zero-reflash ESP32 migration
    assert 'TS_HOSTNAME="ptc-master"' in text
    # Uses piwheels.org + lean requirements-master-lite.txt
    assert "piwheels.org/simple" in text
    assert "requirements-master-lite.txt" in text
    # Avoid colliding with Armbian's existing /dev/zram* swap
    assert "grep -q '/dev/zram'" in text
    # Disable legacy child agent service
    assert "ptc-smartvoice-child.service" in text
    # Preserve existing .env unless --force-env
    assert "--force-env" in text
    # Conditional Wi-Fi watchdog (only if wifi interface exists)
    assert 'ip link show "${WIFI_IFACE}"' in text


def test_ssh_backup_and_restore_master_bundle_wal_safe(monkeypatch, tmp_path):
    # Must block protected board 192.168.100.254
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_backup_master_bundle(
            host="192.168.100.254",
            username="root",
            password="pw",
            output_zip_path=tmp_path / "b.zip",
        )
    with pytest.raises(ValueError, match="192.168.100.254"):
        core.ssh_restore_master_bundle(
            host="192.168.100.254",
            username="root",
            password="pw",
            input_zip_path=tmp_path / "b.zip",
        )

    import zipfile

    import sqlite3

    real_db = tmp_path / "real.db"
    db = sqlite3.connect(real_db)
    db.execute("CREATE TABLE schedules (id INTEGER)")
    db.close()
    out_zip = tmp_path / "master_backup.zip"
    fake_sftp = MagicMock()
    fake_client = MagicMock()
    fake_client.open_sftp.return_value = fake_sftp
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    captured_cmds: list[str] = []

    def _fake_exec_backup(client, cmd, timeout=60.0):
        captured_cmds.append(cmd)
        return 0, "BACKUP_OK", ""

    def _fake_sftp_get(remote_path, local_path):
        with zipfile.ZipFile(local_path, "w") as zf:
            zf.writestr(".env", "NODE_TOKEN=abc\n")
            zf.write(real_db, "pa_schedule.db")

    fake_sftp.get.side_effect = _fake_sftp_get
    monkeypatch.setattr(core, "_ssh_exec", _fake_exec_backup)

    res_b = core.ssh_backup_master_bundle(
        host="192.168.1.142",
        username="root",
        password="pw",
        output_zip_path=out_zip,
    )
    assert res_b["ok"] is True
    assert out_zip.is_file()
    assert any("sqlite3" in c and ".backup" in c for c in captured_cmds)

    # Now test restore (stops service, removes stale -wal/-shm, restarts service)
    captured_restore: list[str] = []

    def _fake_exec_restore(client, cmd, timeout=60.0):
        captured_restore.append(cmd)
        return 0, "RESTORE_OK", ""

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec_restore)
    res_r = core.ssh_restore_master_bundle(
        host="192.168.1.142",
        username="root",
        password="pw",
        input_zip_path=out_zip,
    )
    assert res_r["ok"] is True
    restore_all = "\n".join(captured_restore)
    assert "ptc-smartvoice-master.service" in restore_all
    assert "pa_schedule.db-wal" in restore_all


def test_install_master_lite_supports_debian9_standalone_fallback():
    script_path = REPO_ROOT / "setup" / "master-orangepi-lite" / "install_master_lite.sh"
    text = script_path.read_text(encoding="utf-8")
    assert "cpython-3.11.18" in text
    assert "ffmpeg-release-armhf-static.tar.xz" in text
    assert "pydantic-core" in text
    assert "pypi.org/simple" in text
    for legacy_svc in ("lightdm", "xrdp", "apache2", "mariadb"):
        assert legacy_svc in text


def test_ssh_remote_health_funnel_and_reboot_block_protected_board(monkeypatch):
    for fn_name in ("ssh_check_master_health", "ssh_enable_tailscale_funnel", "ssh_reboot_board"):
        fn = getattr(core, fn_name)
        with pytest.raises(ValueError, match="192.168.100.254"):
            fn(host="192.168.100.254", username="root", password="pw")

    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    monkeypatch.setattr(
        core,
        "_ssh_exec",
        lambda client, cmd, timeout=30.0: (
            0,
            "SVC_MASTER=active\nSVC_TAILSCALE=active\nSVC_WATCHDOG=active\nSVC_ZRAM=active\n"
            "RAM_AVAIL_MB=267\nZRAM_FREE_MB=227\nHEALTH_OK=1\nFUNNEL_URL=https://ptc-master.ts.net\n",
            "",
        ),
    )
    h = core.ssh_check_master_health("192.168.1.142", "root", "0000")
    assert h["ok"] is True
    assert h["services"]["master"] == "active"
    assert h["funnel_url"] == "https://ptc-master.ts.net"

    monkeypatch.setattr(
        core,
        "_ssh_exec",
        lambda client, cmd, timeout=45.0: (
            0,
            "AUTH_URL=https://login.tailscale.com/a/test123\nFUNNEL_URL=\n",
            "",
        ),
    )
    f = core.ssh_enable_tailscale_funnel("192.168.1.142", "root", "0000", hostname="ptc-master")
    assert f["auth_url"] == "https://login.tailscale.com/a/test123"

    monkeypatch.setattr(core, "_ssh_exec", lambda client, cmd, timeout=15.0: (0, "REBOOT_SCHEDULED", ""))
    rb = core.ssh_reboot_board("192.168.1.142", "root", "0000")
    assert rb["ok"] is True


def test_master_desktop_gui_exposes_remote_control_handlers():
    from tools import master_desktop_gui

    for attr in (
        "_ssh_check_master_health",
        "_ssh_enable_tailscale_funnel",
        "_ssh_backup_master_bundle",
        "_ssh_restore_master_bundle",
        "_ssh_reboot_board",
    ):
        assert hasattr(master_desktop_gui.SmartVoiceDesktopSetupApp, attr), f"Missing GUI handler: {attr}"


