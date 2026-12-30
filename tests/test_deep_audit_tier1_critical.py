"""TDD Suite for Tier 1 Critical Fixes:
1. ChildEdgeAgent & ChildAgentLite: wait for non-blocking play_wav, honor prewarm_sec,
   fix watchdog state check, reap killed aplay, emit playback_done, turn relay OFF when cooldown=0.
2. Instant broadcast / TTS Fast-Path: always dispatch real file content SHA-256 (not metadata hash).
3. POST /api/schedules with use_chime=False stores chime_rounds=0; PUT changing preset_id resynths.
4. POST /api/system/storage/prune unpacks is_preset_in_use() tuple so expired unused presets delete.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import tts_thai
from app.core import config
from app.db import database
from app.services.child_agent import ChildEdgeAgent
from app.services.child_agent_lite import AlsaAudioDriver, ChildAgentLite


def _patch_open_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "")
    monkeypatch.setenv("PA_API_KEY", "")
    monkeypatch.setenv("DISPATCH_ONLY", "false")


def _make_wav(path: Path, seconds: float = 0.6) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x01\x00" * int(44100 * seconds))
    return path


def test_child_agent_waits_for_audio_playback_honors_prewarm_and_turns_off_relay(tmp_path: Path) -> None:
    wav = _make_wav(tmp_path / "src.wav", 0.2)
    payload = wav.read_bytes()
    sha = hashlib.sha256(payload).hexdigest()

    relay_events: list[tuple[float, str]] = []
    relay = MagicMock()
    relay._on = False
    relay.is_on.side_effect = lambda: relay._on
    relay.turn_on.side_effect = lambda: (setattr(relay, "_on", True), relay_events.append((time.monotonic(), "ON")))
    relay.turn_off.side_effect = lambda: (setattr(relay, "_on", False), relay_events.append((time.monotonic(), "OFF")))

    playing_until = {"t": 0.0}
    play_started_at = {"t": 0.0}
    audio = MagicMock()

    def _nonblocking_play(_p: str) -> bool:
        now = time.monotonic()
        play_started_at["t"] = now
        playing_until["t"] = now + 0.18
        return True

    audio.play_wav.side_effect = _nonblocking_play
    audio.is_playing.side_effect = lambda: time.monotonic() < playing_until["t"]

    async def _fake_dl(_url: str, _hdrs: dict[str, str]) -> bytes:
        return payload

    sent_events: list[dict] = []

    class _FakeWS:
        async def send(self, txt: str) -> None:
            sent_events.append(json.loads(txt))

    agent = ChildEdgeAgent(
        node_id="opi-zone-1",
        master_http_url="http://127.0.0.1:8000",
        node_token="tok",
        cache_dir=tmp_path / "cache",
        relay=relay,
        audio_driver=audio,
        downloader=_fake_dl,
    )
    agent._active_ws = _FakeWS()

    async def _run() -> None:
        t0 = time.monotonic()
        ok = await agent.handle_command(
            {
                "cmd": "play_now",
                "job_id": "job-123",
                "sha256": sha,
                "audio_url": f"/api/nodes/audio/{sha}",
                "epoch": 5,
                "prewarm_sec": 0.12,
                "cooldown_sec": 0,
            }
        )
        assert ok is True
        assert agent._playback_task is not None
        await asyncio.wait_for(agent._playback_task, timeout=3.0)

        # Must have waited prewarm_sec before calling play_wav
        assert play_started_at["t"] - t0 >= 0.09, "ChildEdgeAgent ignored prewarm_sec!"
        # Must NOT have turned off relay while audio was still playing
        off_times = [ts for ts, ev in relay_events if ev == "OFF"]
        assert off_times, "Relay must turn OFF after playback finishes even when cooldown_sec=0!"
        assert off_times[-1] >= playing_until["t"] - 0.02, "Relay turned OFF mid-playback!"
        # Must emit playback_done back to Master
        assert any(e.get("event") == "playback_done" and e.get("job_id") == "job-123" for e in sent_events)

    asyncio.run(_run())


def test_child_agent_lite_watchdog_prewarm_reap_and_playback_done(tmp_path: Path) -> None:
    # 1. AlsaAudioDriver.stop_immediately() must call proc.wait() after proc.kill()
    drv = AlsaAudioDriver()
    fake_proc = MagicMock()
    drv._proc = fake_proc
    with patch("subprocess.call", return_value=0):
        drv.stop_immediately()
    fake_proc.kill.assert_called_once()
    fake_proc.wait.assert_called_once()

    # 2. ChildAgentLite watchdog must NOT cut relay during BROADCASTING or PRE_WARMING
    wav = _make_wav(tmp_path / "lite.wav", 0.2)
    payload = wav.read_bytes()
    sha = hashlib.sha256(payload).hexdigest()

    relay = MagicMock()
    relay._on = False
    relay.is_on.side_effect = lambda: relay._on
    relay.turn_on.side_effect = lambda: setattr(relay, "_on", True)
    relay.turn_off.side_effect = lambda: setattr(relay, "_on", False)

    audio = MagicMock()
    play_at = {"t": 0.0}

    def _play(_p: str) -> None:
        play_at["t"] = time.monotonic()
        time.sleep(0.05)

    audio.play_wav.side_effect = _play

    sent_ws: list[dict] = []

    class _FakeLiteWS:
        def send_text(self, txt: str) -> None:
            sent_ws.append(json.loads(txt))

    lite = ChildAgentLite(
        node_id="opi-lite-1",
        master_ws_url="ws://127.0.0.1:8000/ws/node/opi-lite-1",
        node_token="tok",
        cache_dir=str(tmp_path / "lite_cache"),
        relay=relay,
        audio=audio,
        downloader=lambda _u, _h: payload,
    )
    lite._active_ws = _FakeLiteWS()
    lite._set_relay(True)
    lite.state = "BROADCASTING"
    lite._relay_on_since = time.monotonic() - 9999.0
    assert lite.check_relay_watchdog() is False, "Watchdog must NOT cut relay while BROADCASTING!"

    # 3. play_now with prewarm_sec + cooldown_sec=0 + epoch > last_emergency_epoch
    lite._set_relay(False)
    lite.state = "STANDBY"
    t0 = time.monotonic()
    assert lite.handle_command(
        {
            "cmd": "play_now",
            "job_id": "lite-job-9",
            "sha256": sha,
            "audio_url": f"/api/nodes/audio/{sha}",
            "epoch": 7,
            "prewarm_sec": 0.12,
            "cooldown_sec": 0,
        }
    ) is True
    assert lite._play_thread is not None
    lite._play_thread.join(timeout=3.0)
    assert play_at["t"] - t0 >= 0.09, "ChildAgentLite ignored prewarm_sec!"
    assert relay.is_on() is False, "ChildAgentLite left relay stuck ON when cooldown_sec=0 / epoch>last!"
    assert lite._relay_on_since is None, "_relay_on_since must stay None after relay turned OFF!"
    assert any(e.get("event") == "playback_done" and e.get("job_id") == "lite-job-9" for e in sent_ws)


def test_instant_broadcast_dispatches_real_file_sha256_not_metadata_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "sha_test.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    database.init_db(db_file)

    wav = _make_wav(cache_dir / "cached_fast.wav", 0.6)
    real_sha = hashlib.sha256(wav.read_bytes()).hexdigest()
    st = wav.stat()
    metadata_hash = hashlib.sha256(f"{wav.name}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8")).hexdigest()
    assert metadata_hash != real_sha

    # Also verify tts_thai cache-hit path itself returns real SHA-256 or API always resolves real SHA-256
    dispatched_payloads: list[dict] = []

    class _FakeHub:
        def get_online_node_ids(self) -> list[str]:
            return ["opi-zone-1"]

        def has_active_broadcast(self) -> bool:
            return False

        async def dispatch_command(self, payload: dict, target_node_ids=None) -> dict[str, bool]:
            dispatched_payloads.append(payload)
            return {"opi-zone-1": True}

        def register_dispatched_job(self, *args, **kwargs) -> None:
            return None

    fake_hub = _FakeHub()
    with TestClient(api_main.app) as client:
        with (
            patch.object(api_main, "get_node_hub", return_value=fake_hub),
            patch.object(
                tts_thai,
                "synthesize_announcement",
                return_value={
                    "audio_path": str(wav),
                    "audio_duration": 0.6,
                    "audio_hash": metadata_hash,  # Simulate old metadata hash from cache/fast-path
                },
            ),
        ):
            r = client.post(
                "/api/broadcast/instant",
                json={"text": "ทดสอบแฮชไฟล์จริง", "prewarm_seconds": 0},
            )
            assert r.status_code == 200
    assert dispatched_payloads, "Expected play_now dispatch to online child node"
    assert dispatched_payloads[-1]["sha256"] == real_sha, (
        f"Dispatched metadata hash {dispatched_payloads[-1]['sha256']} instead of real file SHA-256 {real_sha}"
    )


def test_create_schedule_use_chime_false_persists_zero_and_put_preset_id_resynths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "chime_test.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    database.init_db(db_file)

    wav1 = _make_wav(cache_dir / "sched_v1.wav", 0.6)
    wav2 = _make_wav(cache_dir / "preset_audio.wav", 0.8)
    preset_id = database.create_preset(
        title="ไฟล์เสียงพรีเซ็ต",
        text="",
        voice="custom_audio",
        audio_path=str(wav2),
        is_audio_file=1,
        duration=0.8,
        db_path=db_file,
    )

    synth_calls: list[dict] = []

    def _fake_synth(**kwargs):
        synth_calls.append(kwargs)
        p = wav2 if kwargs.get("source_audio_path") else wav1
        return {
            "audio_path": str(p),
            "audio_duration": 0.8 if kwargs.get("source_audio_path") else 0.6,
            "audio_hash": hashlib.sha256(p.read_bytes()).hexdigest(),
        }

    future_iso = (datetime.now() + timedelta(days=2)).replace(hour=10, minute=15, second=0, microsecond=0).isoformat()
    with TestClient(api_main.app) as client:
        with patch.object(tts_thai, "synthesize_announcement", side_effect=_fake_synth):
            r_create = client.post(
                "/api/schedules",
                json={
                    "title": "ไม่มีกริ่งนำ",
                    "message": "ทดสอบไม่ใส่กริ่ง",
                    "scheduled_time": future_iso,
                    "repeat_pattern": "daily",
                    "use_chime": False,
                    "repeats": 1,
                },
            )
            assert r_create.status_code == 200
            created = r_create.json()
            assert created["chime_rounds"] == 0, f"Expected chime_rounds=0 when use_chime=False, got {created['chime_rounds']}"

            synth_calls.clear()
            r_put = client.put(
                f"/api/schedules/{created['id']}",
                json={"preset_id": preset_id},
            )
            assert r_put.status_code == 200
            assert synth_calls, "PUT changing preset_id MUST trigger resynthesis!"
            assert synth_calls[-1].get("source_audio_path") == str(wav2)
            assert r_put.json()["audio_path"] == str(wav2)


def test_storage_prune_deletes_expired_unused_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_open_env(monkeypatch)
    db_file = tmp_path / "prune_test.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    database.init_db(db_file)

    exp_wav = _make_wav(cache_dir / "expired_preset.wav", 0.6)
    past_iso = (datetime.now() - timedelta(days=2)).isoformat()
    pid = database.create_preset(
        title="พรีเซ็ตหมดอายุ",
        text="ข้อความเก่า",
        audio_path=str(exp_wav),
        expires_at=past_iso,
        db_path=db_file,
    )

    with TestClient(api_main.app) as client:
        r = client.post("/api/system/storage/prune", json={"mode": "expired"})
        assert r.status_code == 200
        body = r.json()
        assert body["deleted_count"] == 1, f"Expected expired unused preset to be pruned, got {body}"
        assert database.get_preset(pid, db_path=db_file) is None
