import asyncio
import hashlib
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.services.child_agent import ChildEdgeAgent


def test_child_stale_epoch_ignored_and_lru_cache_enforced(tmp_path):
    async def _run():
        relay = MagicMock()
        audio = MagicMock()
        agent = ChildEdgeAgent(
            node_id="zone-1",
            cache_dir=tmp_path,
            max_cache_bytes=100,
            relay=relay,
            audio_driver=audio,
        )

        stopped = await agent.handle_command({"cmd": "emergency_stop", "epoch": 10})
        assert stopped is True
        assert agent.last_emergency_epoch == 10
        audio.stop_audio.assert_called_once()
        relay.turn_off.assert_called_once()

        played = await agent.handle_command({"cmd": "play_now", "epoch": 9, "sha256": "a" * 64})
        assert played is False
        relay.turn_on.assert_not_called()
        audio.play_wav.assert_not_called()

        prepared = await agent.handle_command({"cmd": "prepare", "epoch": 9, "sha256": "a" * 64})
        assert prepared is False
        relay.turn_on.assert_not_called()

        old_file = tmp_path / ("1" * 64 + ".wav")
        new_file = tmp_path / ("2" * 64 + ".wav")
        old_file.write_bytes(b"x" * 60)
        new_file.write_bytes(b"y" * 60)
        now = time.time()
        os.utime(old_file, (now - 100, now - 100))
        os.utime(new_file, (now, now))

        agent.enforce_cache_lru()
        remaining = list(tmp_path.glob("*.wav"))
        total = sum(p.stat().st_size for p in remaining)
        assert total <= 100
        assert not old_file.exists()
        assert new_file.exists()

    asyncio.run(_run())


def test_atomic_audio_pull_verifies_sha256_and_rejects_corrupt(tmp_path):
    async def _run():
        payload = b"RIFF" + b"\x00" * 40 + b"audio-data"
        good_sha = hashlib.sha256(payload).hexdigest()
        download_calls = []

        async def fake_downloader(url: str, headers: dict[str, str]) -> bytes:
            download_calls.append((url, headers))
            if "corrupt" in url:
                return b"corrupted-bytes"
            return payload

        agent = ChildEdgeAgent(
            node_id="zone-1",
            master_http_url="http://100.64.0.1:8000",
            node_token="tok-123",
            cache_dir=tmp_path,
            max_cache_bytes=1024,
            relay=MagicMock(),
            audio_driver=MagicMock(),
            downloader=fake_downloader,
        )

        path1 = await agent.ensure_audio_cached(good_sha, f"/api/nodes/audio/{good_sha}")
        assert path1 == tmp_path / f"{good_sha}.wav"
        assert path1.read_bytes() == payload
        assert not (tmp_path / f"{good_sha}.wav.tmp").exists()
        assert len(download_calls) == 1
        assert download_calls[0][1]["X-Node-Token"] == "tok-123"

        path2 = await agent.ensure_audio_cached(good_sha, f"/api/nodes/audio/{good_sha}")
        assert path2 == path1
        assert len(download_calls) == 1

        bad_sha = "b" * 64
        with pytest.raises(ValueError):
            await agent.ensure_audio_cached(bad_sha, "/api/nodes/audio/corrupt")
        assert not (tmp_path / f"{bad_sha}.wav").exists()
        assert not (tmp_path / f"{bad_sha}.wav.tmp").exists()

    asyncio.run(_run())


def test_prepare_play_now_and_relay_manual_commands(tmp_path):
    async def _run():
        payload = b"RIFF" + b"\x00" * 40 + b"sound"
        sha = hashlib.sha256(payload).hexdigest()
        relay = MagicMock()
        audio = MagicMock()

        async def fake_downloader(url: str, headers: dict[str, str]) -> bytes:
            return payload

        agent = ChildEdgeAgent(
            node_id="zone-2",
            cache_dir=tmp_path,
            relay=relay,
            audio_driver=audio,
            downloader=fake_downloader,
        )

        ok_prep = await agent.handle_command(
            {
                "cmd": "prepare",
                "epoch": 1,
                "sha256": sha,
                "audio_url": f"/api/nodes/audio/{sha}",
                "prewarm": True,
            }
        )
        assert ok_prep is True
        relay.turn_on.assert_called_once()
        assert (tmp_path / f"{sha}.wav").exists()

        ok_play = await agent.handle_command(
            {
                "cmd": "play_now",
                "epoch": 1,
                "sha256": sha,
                "audio_url": f"/api/nodes/audio/{sha}",
            }
        )
        assert ok_play is True
        assert relay.turn_on.call_count == 2
        audio.play_wav.assert_called_once_with(str(tmp_path / f"{sha}.wav"))

        ok_on = await agent.handle_command({"cmd": "relay_manual", "state": 1})
        assert ok_on is True
        assert relay.turn_on.call_count == 3

        ok_off = await agent.handle_command({"cmd": "relay_manual", "state": 0})
        assert ok_off is True
        relay.turn_off.assert_called_once()

    asyncio.run(_run())


def test_offline_fallback_and_reconnect_backoff(tmp_path):
    agent = ChildEdgeAgent(
        node_id="zone-1",
        cache_dir=tmp_path,
        relay=MagicMock(),
        audio_driver=MagicMock(),
    )

    assert agent.RECONNECT_BACKOFF_SECONDS == (1, 2, 5, 15)
    assert agent.HEARTBEAT_INTERVAL_SECONDS == 10
    assert agent.next_backoff_delay(0) == 1
    assert agent.next_backoff_delay(1) == 2
    assert agent.next_backoff_delay(2) == 5
    assert agent.next_backoff_delay(3) == 15
    assert agent.next_backoff_delay(10) == 15

    agent.mark_connected(now=100.0)
    assert agent.is_offline_fallback_active(now=200.0) is False

    agent.mark_disconnected(now=200.0)
    assert agent.is_offline_fallback_active(now=259.9) is False
    assert agent.is_offline_fallback_active(now=260.0) is False
    assert agent.is_offline_fallback_active(now=260.1) is True


def test_concurrent_audio_pull_deduplicated_by_hash(tmp_path):
    async def _run():
        payload = b"RIFF" + b"\x00" * 40 + b"concurrent-audio"
        sha = hashlib.sha256(payload).hexdigest()
        calls = 0

        async def slow_downloader(url: str, headers: dict[str, str]) -> bytes:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return payload

        agent = ChildEdgeAgent(
            node_id="zone-1",
            cache_dir=tmp_path,
            relay=MagicMock(),
            audio_driver=MagicMock(),
            downloader=slow_downloader,
        )

        p1, p2, p3 = await asyncio.gather(
            agent.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}"),
            agent.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}"),
            agent.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}"),
        )
        assert calls == 1
        assert p1 == p2 == p3 == tmp_path / f"{sha}.wav"
        assert p1.read_bytes() == payload

    asyncio.run(_run())


def test_audio_pull_retries_and_cleans_tmp_on_failure(tmp_path):
    async def _run():
        payload = b"RIFF" + b"\x00" * 40 + b"retry-ok"
        sha = hashlib.sha256(payload).hexdigest()
        attempts = 0

        async def flaky_downloader(url: str, headers: dict[str, str]) -> bytes:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("transient wifi drop")
            return payload

        agent = ChildEdgeAgent(
            node_id="zone-1",
            cache_dir=tmp_path,
            relay=MagicMock(),
            audio_driver=MagicMock(),
            downloader=flaky_downloader,
            download_timeout=2.0,
            download_max_retries=2,
        )

        cached = await agent.ensure_audio_cached(sha, f"/api/nodes/audio/{sha}")
        assert attempts == 2
        assert cached.read_bytes() == payload
        assert list(tmp_path.glob("*.tmp")) == []

        fail_attempts = 0

        async def always_fail_downloader(url: str, headers: dict[str, str]) -> bytes:
            nonlocal fail_attempts
            fail_attempts += 1
            raise RuntimeError("network unreachable")

        agent_fail = ChildEdgeAgent(
            node_id="zone-1",
            cache_dir=tmp_path,
            relay=MagicMock(),
            audio_driver=MagicMock(),
            downloader=always_fail_downloader,
            download_timeout=1.0,
            download_max_retries=2,
        )
        bad_sha = "c" * 64
        with pytest.raises(RuntimeError):
            await agent_fail.ensure_audio_cached(bad_sha, f"/api/nodes/audio/{bad_sha}")
        assert fail_attempts == 3
        assert list(tmp_path.glob("*.tmp")) == []
        assert not (tmp_path / f"{bad_sha}.wav").exists()

    asyncio.run(_run())


def test_clock_sync_triggers_only_when_drift_exceeds_threshold(tmp_path):
    async def _run():
        applied: list[float] = []
        agent = ChildEdgeAgent(
            node_id="zone-1",
            cache_dir=tmp_path,
            relay=MagicMock(),
            audio_driver=MagicMock(),
            clock_setter=lambda epoch: applied.append(epoch),
        )

        synced_small = agent.sync_clock_if_drifted(1700000001.5, now_epoch=1700000000.0)
        assert synced_small is False
        assert abs(agent.last_clock_drift_sec - 1.5) < 1e-6
        assert applied == []

        synced_edge = agent.sync_clock_if_drifted(1700000002.0, now_epoch=1700000000.0)
        assert synced_edge is False
        assert applied == []

        synced_large = agent.sync_clock_if_drifted(1700000005.0, now_epoch=1700000000.0)
        assert synced_large is True
        assert abs(agent.last_clock_drift_sec - 5.0) < 1e-6
        assert applied == [1700000005.0]

        ok_ts = await agent.handle_command({"cmd": "time_sync", "server_time_epoch": 1700000000.0})
        assert ok_ts is True
        assert applied[-1] == 1700000000.0

        ok_hb = await agent.handle_command({"cmd": "heartbeat_ack", "server_time_epoch": time.time()})
        assert ok_hb is False

    asyncio.run(_run())
