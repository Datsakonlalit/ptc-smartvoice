import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import zipfile

import pytest

from app.core import config
from app.api import main as main_api
from app.audio import tts_thai
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState
from tools import master_manager, master_manager_core as core


def _make_hanging_proc(hang_method: str):
    proc = MagicMock()
    proc.returncode = None
    proc.killed = False
    proc.waited = False

    async def _hang():
        await asyncio.sleep(30)
        return (b"", b"")

    def _kill():
        proc.killed = True
        proc.returncode = -9

    async def _wait():
        proc.waited = True
        if hang_method == "wait" and not proc.killed:
            await asyncio.sleep(30)
        return proc.returncode

    proc.communicate = _hang
    proc.wait = _wait
    proc.kill = _kill
    return proc


def test_speaker_test_aplay_timeout_kills_proc_and_turns_off_relay(tmp_path):
    tone = tmp_path / "test_tone_880hz_15ds.wav"
    tone.write_bytes(b"RIFF" + b"\x00" * 100)
    relay = MagicMock()
    relay.pin_name = "PA20"
    engine = MagicMock()
    engine.audio_driver.get_active_device.return_value = "plughw:0,0"
    proc = _make_hanging_proc("communicate")
    real_wait_for = asyncio.wait_for

    async def _fast_wait_for(aw, timeout=None):
        if timeout is not None and timeout > 1:
            timeout = 0.05
        return await real_wait_for(aw, timeout=timeout)

    async def _run():
        with (
            patch.object(config, "AUDIO_CACHE_DIR", tmp_path),
            patch.object(config, "SIMULATION", False),
            patch.object(main_api.platform, "system", return_value="Linux"),
            patch.object(main_api.scheduler_engine, "get_scheduler_engine", return_value=engine),
            patch.object(main_api, "_ensure_pa_idle"),
            patch.object(main_api, "_dispatch_wav_to_online_nodes", new=AsyncMock(return_value={})),
            patch.object(main_api.gpio_relay, "get_relay", return_value=relay),
            patch.object(main_api.database, "log_audit"),
            patch.object(main_api.config, "load_runtime_config", return_value={"dispatch_only": False}),
            patch.object(main_api.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)),
            patch.object(main_api.asyncio, "wait_for", side_effect=_fast_wait_for),
        ):
            req = SimpleNamespace(duration=1.5, frequency=880.0)
            return await real_wait_for(main_api.test_hardware_speaker(req), timeout=0.4)

    res = asyncio.run(_run())
    assert res["success"] is False
    assert proc.killed is True
    assert proc.waited is True
    relay.turn_off.assert_called_once()


def test_prewarm_22k_ffmpeg_timeout_kills_proc_and_releases_lock(tmp_path):
    src = tmp_path / "src.wav"
    src.write_bytes(b"RIFF" + b"\x00" * 100)
    sha = "deadbeef"
    proc = _make_hanging_proc("wait")
    real_wait_for = asyncio.wait_for

    async def _fast_wait_for(aw, timeout=None):
        if timeout is not None and timeout > 1:
            timeout = 0.05
        return await real_wait_for(aw, timeout=timeout)

    async def _run():
        with (
            patch.object(config, "AUDIO_CACHE_DIR", tmp_path),
            patch.object(main_api.config, "load_runtime_config", return_value={"node_audio_sample_rate": 22050}),
            patch.object(main_api.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)),
            patch.object(main_api.asyncio, "wait_for", side_effect=_fast_wait_for),
        ):
            await real_wait_for(main_api._prewarm_22k_wav_background(src, sha), timeout=0.4)
            lock = main_api._get_resample_lock(f"{sha}_22050")
            assert not lock.locked()

    asyncio.run(_run())
    assert proc.killed is True
    assert proc.waited is True


def test_tts_thai_subprocess_calls_have_timeout(tmp_path):
    seen_timeouts = []

    def _fake_run(cmd, *args, **kwargs):
        seen_timeouts.append((cmd[0], kwargs.get("timeout")))
        return SimpleNamespace(returncode=0, stdout="loudnorm\n1\n", stderr="")

    model = tmp_path / "th_TH-piper.onnx"
    model.write_bytes(b"fake-onnx")
    out_wav = tmp_path / "out.wav"

    tts_thai._has_loudnorm = None
    with (
        patch.object(tts_thai.subprocess, "run", side_effect=_fake_run),
        patch.object(tts_thai.config, "IS_WINDOWS", True),
        patch.object(tts_thai.config, "BASE_DIR", tmp_path),
        patch.object(tts_thai.shutil, "which", side_effect=lambda name: name if name in ("powershell", "piper") else None),
    ):
        (tmp_path / "models").mkdir(exist_ok=True)
        (tmp_path / "models" / "th_TH-piper.onnx").write_bytes(b"fake-onnx")
        tts_thai.has_loudnorm_filter()
        tts_thai._has_thai_sapi_voice()
        tts_thai._synthesize_offline_fallback("สวัสดี", out_wav)

    assert len(seen_timeouts) >= 3
    missing = [item for item in seen_timeouts if not isinstance(item[1], (int, float)) or item[1] <= 0]
    assert missing == [], f"subprocess.run calls missing timeout: {missing}"

    edge_timeouts = []
    call_count = {"n": 0}

    def _fake_edge_ffmpeg(cmd, *args, **kwargs):
        call_count["n"] += 1
        edge_timeouts.append((cmd[0], kwargs.get("timeout")))
        return SimpleNamespace(returncode=1 if call_count["n"] == 1 else 0, stdout="", stderr="")

    class _FakeCommunicate:
        def __init__(self, *args, **kwargs):
            pass

        async def save(self, path):
            Path(path).write_bytes(b"ID3" + b"\x00" * 600)

    fake_edge_tts = SimpleNamespace(Communicate=_FakeCommunicate)
    edge_out = tmp_path / "edge_out.wav"
    with (
        patch.dict("sys.modules", {"edge_tts": fake_edge_tts}),
        patch.object(tts_thai.subprocess, "run", side_effect=_fake_edge_ffmpeg),
        patch.object(tts_thai, "_get_chunk_cache_path", return_value=tmp_path / "chunk_cache.wav"),
    ):
        asyncio.run(tts_thai._synthesize_edge_tts_single("ทดสอบ", "th-TH-PremwadeeNeural", "+0%", edge_out))

    assert len(edge_timeouts) >= 2, f"expected primary + fallback ffmpeg calls, got {edge_timeouts}"
    edge_missing = [item for item in edge_timeouts if not isinstance(item[1], (int, float)) or item[1] <= 0]
    assert edge_missing == [], f"edge-tts ffmpeg calls missing timeout: {edge_missing}"


def test_tts_thai_outro_fade_subprocess_has_timeout(tmp_path):
    seen = []

    def _fake_run(cmd, *args, **kwargs):
        seen.append(kwargs.get("timeout"))
        out = Path(cmd[-1])
        out.write_bytes(b"RIFF" + b"\x00" * 6000)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    intro = tmp_path / "intro_chime.wav"
    intro.write_bytes(b"RIFF" + b"\x00" * 6000)
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "chime_intro.wav").write_bytes(b"RIFF" + b"\x00" * 6000)

    with (
        patch.object(tts_thai.config, "AUDIO_CACHE_DIR", tmp_path),
        patch.object(tts_thai.config, "BASE_DIR", tmp_path),
        patch.object(tts_thai.subprocess, "run", side_effect=_fake_run),
        patch.object(tts_thai.shutil, "which", return_value="ffmpeg"),
    ):
        tts_thai.ensure_outro_chime_file(force_regenerate=True)

    assert len(seen) >= 2, f"expected rev + fade calls, got {seen}"
    assert all(isinstance(t, (int, float)) and t > 0 for t in seen), f"missing timeout in outro ffmpeg: {seen}"


def test_ssh_restore_master_bundle_blocks_backslash_zip_slip(tmp_path):
    zpath = tmp_path / "bad_backup.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("..\\evil.txt", "pwned")

    with (
        patch.object(zipfile.ZipFile, "namelist", return_value=["..\\evil.txt"]),
        patch.object(core, "_assert_not_protected_board", return_value="10.0.0.2"),
        patch.object(core, "_open_ssh_client", side_effect=AssertionError("must not reach SSH")),
    ):
        with pytest.raises(ValueError, match="ไม่ปลอดภัย"):
            core.ssh_restore_master_bundle(
                host="10.0.0.2",
                username="root",
                password="pw",
                input_zip_path=zpath,
            )


def test_scheduler_warm_pulse_waits_before_play_wav(tmp_path):
    wav = tmp_path / "msg.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 100)
    events = []

    eng = SchedulerEngine(db_path=str(tmp_path / "test.db"))
    eng.relay = MagicMock()
    eng.relay.is_on.return_value = True
    eng.relay.pin_name = "PA20"
    eng.audio_driver = MagicMock()
    eng.audio_driver.play_zero_pcm_warm.side_effect = lambda duration=0.05: events.append(("warm", duration))
    eng.audio_driver.play_wav.side_effect = lambda path: events.append(("play_wav", str(path)))
    eng.audio_driver.is_playing.return_value = False
    eng.current_state = SystemState.STANDBY

    real_sleep = asyncio.sleep

    async def _track_sleep(delay):
        events.append(("sleep", delay))
        await real_sleep(0)

    item = {
        "type": "instant",
        "skip_prewarm": True,
        "schedule": {
            "id": 1,
            "title": "test",
            "message": "hello",
            "audio_path": str(wav),
            "audio_duration": 0.01,
        },
        "future": None,
    }

    async def _run():
        with (
            patch.object(eng, "_set_state"),
            patch("app.scheduler.scheduler_engine.asyncio.sleep", side_effect=_track_sleep),
            patch("app.scheduler.scheduler_engine.log_audit"),
        ):
            await eng._process_queued_broadcast(item)

    asyncio.run(_run())

    warm_idx = next(i for i, e in enumerate(events) if e[0] == "warm")
    play_idx = next(i for i, e in enumerate(events) if e[0] == "play_wav")
    between = events[warm_idx + 1 : play_idx]
    assert any(e[0] == "sleep" and e[1] >= 0.05 for e in between), f"expected sleep >= 0.05 between warm and play_wav, got {events}"


def test_master_manager_rejects_oversized_content_length(tmp_path):
    handler_cls = master_manager._make_handler(tmp_path)
    handler = handler_cls.__new__(handler_cls)
    handler.headers = {"Content-Length": str(2 * 1024 * 1024)}
    read_called = False

    class _SpyRfile(io.BytesIO):
        def read(self, n=-1):
            nonlocal read_called
            read_called = True
            return b"{}"

    handler.rfile = _SpyRfile()
    with pytest.raises(ValueError, match="Payload too large"):
        handler._read_json_body()
    assert read_called is False


def test_nodes_audio_sets_identity_encoding_header(tmp_path):
    from fastapi.testclient import TestClient

    sha = "a" * 64
    wav = tmp_path / f"{sha}.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 1024)

    with (
        patch.object(config, "AUDIO_CACHE_DIR", tmp_path),
        patch.object(main_api.config, "load_runtime_config", return_value={"node_token": "tok", "node_audio_sample_rate": 0}),
    ):
        client = TestClient(main_api.app)
        resp = client.get(
            f"/api/nodes/audio/{sha}",
            headers={"x-node-token": "tok", "Accept-Encoding": "gzip"},
        )

    assert resp.status_code == 200
    assert resp.headers.get("content-encoding") == "identity"
    assert resp.content.startswith(b"RIFF")


def test_dispatch_wav_skips_play_now_when_copy2_fails(tmp_path):
    wav = tmp_path / "src.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 100)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    hub = MagicMock()
    hub.get_online_node_ids.return_value = ["node-1"]
    hub.dispatch_command = AsyncMock(return_value={"node-1": True})
    engine = SimpleNamespace(prewarm_seconds=2, cooldown_seconds=5, emergency_epoch=0)

    with (
        patch.object(config, "AUDIO_CACHE_DIR", cache_dir),
        patch.object(main_api, "get_node_hub", return_value=hub),
        patch.object(main_api.database, "list_nodes", return_value=[]),
        patch.object(main_api, "_prewarm_22k_wav_background", new=AsyncMock()),
        patch.object(main_api.shutil, "copy2", side_effect=OSError("disk full")),
    ):
        res = asyncio.run(main_api._dispatch_wav_to_online_nodes(wav, engine))

    assert res == {}
    hub.dispatch_command.assert_not_awaited()


def test_compile_esp32_firmware_cached_falls_back_to_platformio(tmp_path):
    pio_dir = tmp_path / "firmware" / "esp32c3_pa_node"
    src_dir = pio_dir / "src"
    src_dir.mkdir(parents=True)
    (pio_dir / "platformio.ini").write_text("[env:esp32c3_pa_node]\n", encoding="utf-8")
    (src_dir / "config.h.example").write_text('#define WIFI_SSID "x"\n', encoding="utf-8")
    (src_dir / "main.cpp").write_text("void setup(){}\n", encoding="utf-8")

    build_dir = pio_dir / ".pio" / "build" / "esp32c3_pa_node"
    build_dir.mkdir(parents=True)
    cache_root = tmp_path / "bin_cache"
    seen_cmds = []

    def _fake_run(cmd, cwd=None, **kwargs):
        seen_cmds.append((list(cmd), cwd))
        (build_dir / "firmware.bin").write_bytes(b"\xE9" + b"\x00" * 2048)
        (build_dir / "bootloader.bin").write_bytes(b"\xE9" + b"\x01" * 1024)
        (build_dir / "partitions.bin").write_bytes(b"\xAA" * 512)
        return SimpleNamespace(returncode=0, stdout="[SUCCESS]\n", stderr="")

    with (
        patch.object(core, "_find_arduino_cli", return_value=None),
        patch.object(core, "_get_esp32_bin_cache_root", return_value=cache_root),
        patch.object(core.shutil, "which", side_effect=lambda name: "pio.exe" if name == "pio" else None),
        patch.object(core.subprocess, "run", side_effect=_fake_run),
    ):
        res = core.compile_esp32_firmware_cached(tmp_path)

    assert res["ok"] is True, res
    assert seen_cmds and seen_cmds[0][0] == ["pio.exe", "run"]
    assert Path(seen_cmds[0][1]) == pio_dir
    assert Path(res["app_bin"]).is_file()
    assert Path(res["bootloader_bin"]).is_file()
    assert Path(res["partitions_bin"]).is_file()


