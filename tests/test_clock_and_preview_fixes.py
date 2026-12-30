from datetime import datetime
from fastapi.testclient import TestClient
import pytest
from unittest.mock import patch

from app.api.main import app
from app.hardware import rtc_time

client = TestClient(app)

def test_rtc_time_set_system_and_rtc_time_simulation():
    now = datetime.now()
    res = rtc_time.set_system_and_rtc_time(now)
    assert res is True


def test_time_sync_endpoint():
    now_iso = datetime.now().isoformat()
    resp = client.post("/api/time/sync", json={"client_timestamp": now_iso})
    assert resp.status_code == 200
    data = resp.json()
    assert "server_time" in data
    assert "diff_seconds" in data
    assert data["applied"] is True


def test_tts_preview_inline_disposition():
    payload = {
        "text": "ทดสอบระบบเสียง วิทยาลัยเทคนิคแพร่",
        "voice": "female",
        "speed": "1.00x",
        "use_chime": True,
        "repeats": 1,
        "use_outro": True,
    }
    with patch("app.audio.tts_thai.synthesize_announcement") as mock_synth:
        from pathlib import Path
        dummy_wav = Path("static/chime_intro.wav")
        if not dummy_wav.exists():
            dummy_wav = Path("tests/data/test.wav")
        mock_synth.return_value = {
            "audio_path": str(dummy_wav.resolve()),
            "duration_sec": 2.5,
        }
        resp = client.post("/api/tts/preview", json=payload)
        assert resp.status_code == 200
        # Verify Content-Disposition is inline (NOT attachment)
        cd = resp.headers.get("content-disposition", "")
        assert "inline" in cd
        assert "attachment" not in cd
        assert resp.headers.get("content-type") == "audio/wav"
