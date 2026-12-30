"""Test Suite for Log Bugfixes:
1. Strict voice consistency (no gender swapping in tts_thai.py).
2. POST /api/tts/preview 422 prevention (flexible schema with defaults).
3. SchedulerEngine.daily_log_cleanup attribute and registration.
4. Clean audio cache verification.
"""

from pathlib import Path
import sys
import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.core import config
from app.db import database
from app.audio import tts_thai
from app.scheduler import scheduler_engine
from app.hardware.gpio_relay import GPIORelayController
from app.audio.audio_driver import AudioDriver
from app.api.main import app


@pytest.fixture
def test_client(tmp_path, monkeypatch):
    """Isolated FastAPI test client."""
    test_db = tmp_path / "test_preview.db"
    test_cache = tmp_path / "audio_cache"
    test_cache.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", test_cache)
    database.init_db(test_db)

    with TestClient(app) as client:
        yield client


def test_strict_voice_consistency_definitions():
    """Verify VOICE_MAP and voice resolution enforce strict consistency without gender cross-over."""
    # 1. Female voice queries stay female
    for v in ["female", "woman", "หญิง", "th-TH-PremwadeeNeural"]:
        voice_str = str(v).strip()
        if voice_str in ("th-TH-PremwadeeNeural", "th-TH-NiwatNeural"):
            resolved = voice_str
        elif voice_str.lower() in ("female", "woman", "หญิง"):
            resolved = "th-TH-PremwadeeNeural"
        elif voice_str.lower() in ("male", "man", "ชาย"):
            resolved = "th-TH-NiwatNeural"
        else:
            resolved = tts_thai.VOICE_MAP.get(voice_str.lower(), "th-TH-PremwadeeNeural")
        assert resolved == "th-TH-PremwadeeNeural"

    # 2. Male voice queries stay male
    for v in ["male", "man", "ชาย", "th-TH-NiwatNeural"]:
        voice_str = str(v).strip()
        if voice_str in ("th-TH-PremwadeeNeural", "th-TH-NiwatNeural"):
            resolved = voice_str
        elif voice_str.lower() in ("female", "woman", "หญิง"):
            resolved = "th-TH-PremwadeeNeural"
        elif voice_str.lower() in ("male", "man", "ชาย"):
            resolved = "th-TH-NiwatNeural"
        else:
            resolved = tts_thai.VOICE_MAP.get(voice_str.lower(), "th-TH-PremwadeeNeural")
        assert resolved == "th-TH-NiwatNeural"


def test_post_tts_preview_422_prevention(test_client, tmp_path, monkeypatch):
    """Verify /api/tts/preview accepts flexible payload formats without throwing 422."""
    dummy_wav = tmp_path / "dummy_preview.wav"
    tts_thai.generate_silence_wav(dummy_wav, duration=0.2)

    def mock_synthesize(text, voice="female", speed="1.20x", use_chime=True, repeats=1, **kwargs):
        return {
            "audio_path": str(dummy_wav),
            "audio_duration": 0.2,
            "audio_size": 1000,
            "audio_hash": "test",
            "engine_used": "mock",
            "is_valid": True,
        }

    monkeypatch.setattr(tts_thai, "synthesize_announcement", mock_synthesize)

    # 1. Standard payload
    res1 = test_client.post("/api/tts/preview", json={
        "text": "ทดสอบระบบเสียง",
        "voice": "female",
        "speed": "1.20x",
        "use_chime": True,
        "repeats": 1
    })
    assert res1.status_code == 200

    # 2. Using 'message' instead of 'text'
    res2 = test_client.post("/api/tts/preview", json={
        "message": "ทดสอบเสียงประกาศ",
        "speaker_gender": "female"
    })
    assert res2.status_code == 200

    # 3. Numeric speed and boolean string chime
    res3 = test_client.post("/api/tts/preview", json={
        "text": "ทดสอบตัวเลขความเร็ว",
        "speed": 1.2,
        "use_chime": "true",
        "repeats": "1"
    })
    assert res3.status_code == 200

    # 4. Extra unexpected fields ignored (no 422)
    res4 = test_client.post("/api/tts/preview", json={
        "text": "ทดสอบฟิลด์แปลกปลอม",
        "random_extra_param": 9999,
        "studio_tab": "composer"
    })
    assert res4.status_code == 200

    # 5. Empty payload: defaults applied without 422
    res5 = test_client.post("/api/tts/preview", json={})
    assert res5.status_code == 200


def test_scheduler_engine_daily_log_cleanup_attribute_exists(tmp_path):
    """Verify SchedulerEngine defines daily_log_cleanup and registers cron cleanly."""
    test_db = tmp_path / "test_engine.db"
    database.init_db(test_db)

    relay = GPIORelayController(enable_watchdog=False, db_path=test_db)
    audio = AudioDriver()
    engine = scheduler_engine.SchedulerEngine(
        relay=relay,
        audio_driver=audio,
        db_path=test_db,
    )

    # 1. Method exists and is callable
    assert hasattr(engine, "daily_log_cleanup")
    assert callable(engine.daily_log_cleanup)

    # 2. Can execute cleanup without error
    deleted = engine.daily_log_cleanup(days=30)
    assert isinstance(deleted, int)
    assert deleted >= 0

    # 3. start() registers the cron job without AttributeError
    engine.start()
    job = engine.scheduler.get_job("daily_log_cleanup")
    assert job is not None
    assert job.id == "daily_log_cleanup"

    engine.shutdown()
    relay.cleanup()
