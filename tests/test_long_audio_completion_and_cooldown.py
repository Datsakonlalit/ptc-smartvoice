import asyncio
import time
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.core import config
from app.hardware.gpio_relay import GPIORelayController
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState


def _make_wav(path: Path, seconds: float = 0.2) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


def test_default_cooldown_is_one_minute():
    assert config.COOLDOWN_SECONDS == 60


def test_scheduler_waits_for_audio_finish_and_full_cooldown(tmp_path):
    """Relay must stay ON while audio_driver.is_playing() is True even past expected duration,
    and then wait full cooldown_seconds after playback finishes before turning OFF."""
    wav_file = _make_wav(tmp_path / "long_mock.wav", seconds=0.1)
    db_path = tmp_path / "test.db"
    from app.db.database import init_db
    init_db(db_path=db_path)

    relay = GPIORelayController(enable_watchdog=False, db_path=db_path)

    playing_until = 0.0
    events: list[tuple[str, float]] = []

    class FakeAudioDriver:
        def play_zero_pcm_warm(self, duration: float = 0.05) -> bool:
            return True

        def play_wav(self, path) -> bool:
            nonlocal playing_until
            playing_until = time.monotonic() + 0.5  # Plays 0.5s even though DB says 0.1s
            events.append(("play_start", time.monotonic()))
            return True

        def is_playing(self) -> bool:
            return time.monotonic() < playing_until

        def stop_audio(self) -> bool:
            nonlocal playing_until
            playing_until = 0.0
            return True

    orig_turn_off = relay.turn_off

    def tracked_turn_off() -> bool:
        events.append(("relay_off", time.monotonic()))
        return orig_turn_off()

    relay.turn_off = tracked_turn_off  # type: ignore[method-assign]

    engine = SchedulerEngine(
        relay=relay,
        audio_driver=FakeAudioDriver(),  # type: ignore[arg-type]
        db_path=db_path,
        prewarm_seconds=0.0,
        dac_wake_seconds=0.0,
        cooldown_seconds=0.4,
    )

    async def _run():
        sched = {
            "id": 1,
            "title": "Long Audio Test",
            "audio_path": str(wav_file),
            "audio_duration": 0.1,
            "repeat_pattern": "daily",
        }
        await engine._execute_job_pipeline(sched, skip_prewarm=True)
        engine.shutdown()

    asyncio.run(_run())

    play_t = next(t for name, t in events if name == "play_start")
    off_t = next(t for name, t in events if name == "relay_off")
    # Must wait >= 0.5s (actual audio finish) + 0.4s (cooldown) = 0.9s total
    assert (off_t - play_t) >= 0.85, f"Relay cut too early: {off_t - play_t:.3f}s"
    assert relay.is_on() is False
