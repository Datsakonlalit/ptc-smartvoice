"""Tests for uploaded audio preset preview and Studio Audio Mode integration.

Covers:
- tts_thai.synthesize_announcement with source_audio_path
- GET /api/presets/{preset_id}/audio streaming endpoint
- POST /api/broadcast/now with preset_id
- POST /api/schedules with preset_id
- Frontend UI elements in static/index.html for library audio preview and Studio Audio Mode
"""

import os
import wave
import struct
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from app.db import database
from app.core import config
from app.audio import tts_thai
from app.api.main import app

client = TestClient(app)


def create_dummy_wav(filepath: Path, duration_sec: float = 1.0, sample_rate: int = 44100):
    filepath.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(sample_rate * duration_sec)
    with wave.open(str(filepath), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        # 440 Hz sine-like square tone or quiet signal
        data = bytearray()
        for i in range(n_frames):
            val = int(32767.0 * 0.1 * (1 if (i % 100 < 50) else -1))
            packed = struct.pack("<hh", val, val)
            data.extend(packed)
        wf.writeframes(data)
    return filepath


@pytest.fixture
def dummy_audio_preset(tmp_path):
    database.init_db()
    audio_dir = Path("audio_presets")
    audio_dir.mkdir(parents=True, exist_ok=True)
    wav_file = audio_dir / f"test_preset_{os.getpid()}_{id(tmp_path)}.wav"
    create_dummy_wav(wav_file, duration_sec=1.2)

    preset_id = database.create_preset(
        title="เพลงชาติโรงเรียน (ทดสอบ)",
        text="",
        voice="custom_audio",
        speed=1.0,
        use_chime=0,
        repeats=1,
        use_outro=0,
        audio_path=str(wav_file),
        is_audio_file=1,
        duration=1.2,
    )

    yield preset_id, wav_file

    # Cleanup
    if wav_file.exists():
        try:
            wav_file.unlink()
        except OSError:
            pass
    try:
        database.delete_preset(preset_id)
    except Exception:
        pass


def test_synth_custom_audio(tmp_path):
    """Test tts_thai.synthesize_announcement with source_audio_path bypasses TTS."""
    source_wav = tmp_path / "test_source.wav"
    create_dummy_wav(source_wav, duration_sec=1.5)

    res = tts_thai.synthesize_announcement(
        text="",
        voice="custom_audio",
        source_audio_path=source_wav,
        use_chime=False,
        repeats=1,
        use_outro=False,
    )

    assert res is not None
    assert res.get("is_valid") is True
    assert res.get("engine_used") == "custom_audio"
    assert res.get("audio_duration") > 0
    assert Path(res["audio_path"]).exists()


def test_get_preset_audio(dummy_audio_preset):
    """Test GET /api/presets/{preset_id}/audio returns WAV file with proper streaming headers."""
    preset_id, wav_file = dummy_audio_preset

    # 1. Valid request
    res = client.get(f"/api/presets/{preset_id}/audio")
    assert res.status_code == 200
    assert "audio/wav" in res.headers.get("Content-Type", "")
    assert res.headers.get("Content-Disposition") == "inline"
    assert "no-cache" in res.headers.get("Cache-Control", "")
    assert res.headers.get("Content-Encoding") == "identity"
    assert len(res.content) > 100

    # 2. Non-existent preset -> 404
    res_404 = client.get("/api/presets/999999/audio")
    assert res_404.status_code == 404

    # 3. Text preset (is_audio_file = 0) -> 404
    text_preset_id = database.create_preset(
        title="ข้อความตัวหนังสือ",
        text="สวัสดีตอนเช้า",
        voice="female",
    )
    try:
        res_text = client.get(f"/api/presets/{text_preset_id}/audio")
        assert res_text.status_code == 404
    finally:
        database.delete_preset(text_preset_id)

    # 4. Preset with missing physical file -> 404
    missing_preset_id = database.create_preset(
        title="ไฟล์ที่หายไป",
        text="",
        voice="custom_audio",
        audio_path="audio_presets/non_existent_file_xyz.wav",
        is_audio_file=1,
        duration=5.0,
    )
    try:
        res_missing = client.get(f"/api/presets/{missing_preset_id}/audio")
        assert res_missing.status_code == 404
    finally:
        database.delete_preset(missing_preset_id)


def test_broadcast_instant_with_preset(dummy_audio_preset):
    """Test POST /api/broadcast/now with preset_id uses custom audio file."""
    preset_id, wav_file = dummy_audio_preset

    payload = {
        "preset_id": preset_id,
        "mode": "standard",
        "prewarm_seconds": 0.5,
        "use_chime": False,
        "use_outro": False,
    }
    res = client.post("/api/broadcast/now", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data.get("success") is True


def test_create_schedule_with_preset(dummy_audio_preset):
    """Test POST /api/schedules with preset_id saves schedule with custom audio."""
    preset_id, wav_file = dummy_audio_preset
    from datetime import datetime, timedelta

    target_time = (datetime.now() + timedelta(days=2)).replace(hour=8, minute=0, second=0).isoformat()
    payload = {
        "title": "เปิดเพลงชาติตอนเช้า",
        "preset_id": preset_id,
        "scheduled_time": target_time,
        "repeat_pattern": "daily",
        "use_chime": False,
        "use_outro": False,
    }
    res = client.post("/api/schedules", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data.get("title") == "เปิดเพลงชาติตอนเช้า"
    assert data.get("audio_path") is not None
    assert Path(data["audio_path"]).exists()

    # Cleanup schedule
    sched_id = data.get("id")
    if sched_id:
        database.delete_schedule(sched_id)


def test_preset_library_ui():
    """Verify static/index.html includes audio preview button and stop controller for presets."""
    html_path = config.BASE_DIR / "tests" / "_built" / "index.html"
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")

    assert "togglePresetAudioPreview" in content
    assert "btn-preview-preset" in content or "ฟังเสียง" in content


def test_studio_audio_mode_ui():
    """Verify static/index.html includes Studio Audio Mode banner, controls, and cancel toggle."""
    html_path = config.BASE_DIR / "tests" / "_built" / "index.html"
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")

    assert "studioAudioFileBanner" in content
    assert "cancelStudioAudioMode" in content
    assert "โหมดเล่นไฟล์เสียงที่อัปโหลด" in content
