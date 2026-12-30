import asyncio
from unittest.mock import MagicMock, patch

from app.db.database import init_db
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState


def test_emergency_stop_increments_epoch_and_cuts_relay_and_audio(tmp_path):
    async def _run():
        db = tmp_path / "test.db"
        init_db(db)
        engine = SchedulerEngine(db_path=db)
        engine.relay = MagicMock()
        engine.audio_driver = MagicMock()
        engine.relay.is_on.return_value = True

        before = engine.emergency_epoch
        res = await engine.emergency_stop(actor="test_suite")

        assert res is True
        assert engine.emergency_epoch == before + 1
        engine.audio_driver.stop_audio.assert_called_once()
        engine.relay.turn_off.assert_called_once()
        assert engine.current_state == SystemState.STANDBY

    asyncio.run(_run())


def test_emergency_stop_during_synthesis_aborts_instant_broadcast(tmp_path):
    """If Emergency Stop fires while TTS is synthesizing, relay MUST NOT turn ON and audio MUST NOT play."""
    async def _run():
        db = tmp_path / "test2.db"
        init_db(db)
        engine = SchedulerEngine(db_path=db)
        engine.relay = MagicMock()
        engine.relay.is_on.return_value = False
        engine.audio_driver = MagicMock()

        def fake_synth(**kwargs):
            # Simulate Emergency Stop arriving during synthesis
            engine.emergency_epoch += 1
            return {"audio_path": str(tmp_path / "fake.wav"), "audio_duration": 5.0}

        with patch("app.scheduler.scheduler_engine.tts_thai.synthesize_announcement", side_effect=fake_synth):
            ok = await engine.trigger_instant_broadcast(text="ทดสอบหยุดฉุกเฉินระหว่างสังเคราะห์", mode="urgent")

        assert ok is False
        engine.relay.turn_on.assert_not_called()
        engine.audio_driver.play_wav.assert_not_called()

    asyncio.run(_run())
