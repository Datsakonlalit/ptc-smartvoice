import re
import pytest
from pathlib import Path
from fastapi.testclient import TestClient
from app.api.main import app
from app.audio.tts_thai import preprocess_thai_text

def test_preprocess_thai_text_collapses_excessive_repeated_characters():
    # Long trailing runs of repetitive characters break acoustic models and Edge-TTS tokenizer
    raw_text = "ข้อความทดสอบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบบ"
    cleaned = preprocess_thai_text(raw_text)
    # Consecutive 'บ' should not exceed 2
    assert "บบบบ" not in cleaned
    assert "บบบ" not in cleaned
    assert cleaned.endswith("บบ")

def test_preset_browser_playback_uses_blob_not_json():
    html_path = Path("tests/_built/index.html")
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")
    
    # Locate playPresetInBrowser function
    match = re.search(r"async function playPresetInBrowser\(.*?\)\s*\{(.*?)\n  \}", content, re.DOTALL)
    assert match is not None, "playPresetInBrowser function not found"
    fn_body = match.group(1)
    
    # Must NOT call .json() on /api/tts/preview response
    assert "synthRes.json()" not in fn_body, "playPresetInBrowser mistakenly treats binary WAV response as JSON"
    # Must call .blob() and URL.createObjectURL
    assert "synthRes.blob()" in fn_body
    assert "URL.createObjectURL" in fn_body

def test_api_tts_preview_returns_valid_wav_binary():
    client = TestClient(app)
    res = client.post(
        "/api/tts/preview",
        json={
            "text": "ข้อความทดสอบ",
            "voice": "female",
            "speed": "1.00x",
            "use_chime": False,
            "repeats": 1,
            "use_outro": False
        }
    )
    assert res.status_code == 200
    assert res.headers.get("content-type") == "audio/wav"
    assert len(res.content) > 1000
    assert res.content[:4] == b"RIFF"
    assert res.content[8:12] == b"WAVE"
