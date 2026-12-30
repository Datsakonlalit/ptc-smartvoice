import time
from app.db.database import init_db
from app.hardware.gpio_relay import GPIORelayController


def test_watchdog_does_not_cut_power_while_audio_playing(tmp_path, monkeypatch):
    db_file = tmp_path / "wd.db"
    init_db(db_file)
    playing = {"active": True}
    relay = GPIORelayController(
        max_on_seconds=0.25,
        watchdog_interval=0.05,
        enable_watchdog=True,
        db_path=db_file,
    )
    monkeypatch.setattr(relay, "_is_audio_playing", lambda: playing["active"])

    try:
        relay.turn_on()
        time.sleep(0.45)
        # Still playing audio past max_on_seconds -> must NOT cut power
        assert relay.is_on() is True
        assert not relay.watchdog_triggered.is_set()

        # Audio finishes -> watchdog cuts power after max_on_seconds
        playing["active"] = False
        triggered = relay.watchdog_triggered.wait(timeout=1.5)
        assert triggered is True
        assert relay.is_on() is False
    finally:
        relay.stop_watchdog()
