import asyncio
import time
from pathlib import Path

from app.db.database import init_db
from app.hardware.gpio_relay import GPIORelayController
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState


class _SlowAudioDriver:
    """Fake AudioDriver that keeps is_playing() True longer than DB duration."""

    def __init__(self, real_play_seconds: float = 0.55) -> None:
        self.real_play_seconds = real_play_seconds
        self._play_end: float = 0.0
        self.played_paths: list[str] = []

    def play_zero_pcm_warm(self, duration: float = 0.05) -> bool:
        return True

    def play_wav(self, wav_path: Path | str, **kwargs) -> bool:
        self.played_paths.append(str(wav_path))
        self._play_end = time.monotonic() + self.real_play_seconds
        return True

    def is_playing(self) -> bool:
        return time.monotonic() < self._play_end

    def stop_audio(self) -> bool:
        self._play_end = 0.0
        return True


def test_scheduler_waits_until_audio_driver_finishes_playing(tmp_path: Path):
    db_file = tmp_path / "sched.db"
    init_db(db_file)
    wav_file = tmp_path / "long.wav"
    wav_file.write_bytes(b"RIFF" + b"\x00" * 100)

    relay = GPIORelayController(enable_watchdog=False, db_path=db_file)
    audio = _SlowAudioDriver(real_play_seconds=0.55)
    engine = SchedulerEngine(
        relay=relay,
        audio_driver=audio,
        prewarm_seconds=0.0,
        cooldown_seconds=0.0,
        db_path=db_file,
    )

    async def _run():
        t0 = time.monotonic()
        await engine._process_queued_broadcast({
            "type": "instant",
            "schedule": {
                "id": 99,
                "title": "Long Track Test",
                "audio_path": str(wav_file),
                "audio_duration": 0.15,  # Shorter than actual playback (0.55s)
            },
            "skip_prewarm": True,
        })
        return time.monotonic() - t0

    elapsed = asyncio.run(_run())
    assert elapsed >= 0.50, f"Scheduler exited early at {elapsed:.2f}s while audio was still playing!"
    assert not audio.is_playing()
    assert engine.current_state == SystemState.STANDBY


def test_watchdog_duration_immune_to_wall_clock_jump(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "wd_mono.db"
    init_db(db_file)
    relay = GPIORelayController(
        max_on_seconds=600.0,
        enable_watchdog=False,
        db_path=db_file,
    )
    fake_wall = {"t": 1_700_000_000.0}
    monkeypatch.setattr(time, "time", lambda: fake_wall["t"])

    relay.turn_on()
    # Simulate NTP stepping wall clock forward by +1 hour (3600s)
    fake_wall["t"] += 3600.0
    on_dur = relay.get_on_duration()
    assert on_dur < 5.0, f"get_on_duration() jumped to {on_dur:.1f}s on wall-clock NTP step!"
