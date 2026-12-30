import os
import re
import pytest
from pathlib import Path
from fastapi.testclient import TestClient
from app.api.main import app
from app.db import database
from app.core import config
from app.audio import tts_thai

@pytest.fixture
def client():
    return TestClient(app)

def test_put_preset_invalidates_old_audio_cache(client):
    # 1. Create a TTS preset
    p_id = database.create_preset(
        title="ทดสอบก่อนแก้ไข",
        text="ข้อความก่อนแก้ไขเดิม",
        voice="female",
        speed=1.0,
        use_chime=1,
        repeats=1,
        use_outro=1,
    )
    assert p_id > 0
    
    # 2. Synthesize audio to establish the cache
    clean_text = tts_thai.preprocess_thai_text("ข้อความก่อนแก้ไขเดิม").strip()
    cache_path = tts_thai.get_announcement_cache_path(
        clean_text, "th-TH-PremwadeeNeural", "1.00x", None, True, 1, use_outro=True
    )
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(b"RIFF" + b"\x00" * 200 + b"WAVE" + b"\x00" * 1000)
    assert cache_path.exists()
    
    # 3. Update preset via PUT
    update_res = client.put(
        f"/api/presets/{p_id}",
        json={
            "title": "ทดสอบหลังแก้ไข",
            "text": "ข้อความที่ได้รับการแก้ไขใหม่แล้ว",
            "voice": "female",
            "speed": "1.00x",
            "use_chime": 1,
            "repeats": 1,
            "use_outro": 1,
        }
    )
    assert update_res.status_code == 200
    updated_data = update_res.json()
    assert updated_data["title"] == "ทดสอบหลังแก้ไข"
    assert updated_data["text"] == "ข้อความที่ได้รับการแก้ไขใหม่แล้ว"
    
    # 4. Old cache must have been invalidated (unlinked)
    assert not cache_path.exists(), "Old cached audio file was not deleted upon preset update"

def test_put_preset_updates_audio_file_title(client):
    # Create audio file preset
    p_id = database.create_preset(
        title="เพลงชาติเดิม",
        text="",
        is_audio_file=1,
        audio_path="national_anthem.wav",
        duration=30.0,
    )
    assert p_id > 0
    
    # Update title only
    res = client.put(f"/api/presets/{p_id}", json={"title": "เพลงชาติไทย ฉบับทางการ"})
    assert res.status_code == 200
    data = res.json()
    assert data["title"] == "เพลงชาติไทย ฉบับทางการ"
    assert data["is_audio_file"] == 1

def test_frontend_preset_row_has_edit_button_and_studio_filtering():
    html_path = Path("tests/_built/index.html")
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")
    
    # 1. Preset row must have edit button calling openPresetModal
    assert 'btn-preset-edit' in content, "Preset row missing edit button class 'btn-preset-edit'"
    assert 'openPresetModal' in content
    assert '✏️ แก้ไข' in content or 'แก้ไข' in content
    
    # 2. Studio chips must filter is_enabled
    assert 'renderStudioPresetChips' in content
    # Check that studio chips filtering excludes is_enabled === 0
    match_chips = re.search(r"function renderStudioPresetChips\(.*?\)\s*\{(.*?)\n  \}", content, re.DOTALL)
    assert match_chips is not None, "renderStudioPresetChips function missing"
    chips_body = match_chips.group(1)
    assert "is_enabled" in chips_body, "renderStudioPresetChips must filter by is_enabled"
    
    # 3. togglePresetStatus must trigger renderStudioPresetChips()
    match_toggle = re.search(r"async function togglePresetStatus\(.*?\)\s*\{(.*?)\n  \}", content, re.DOTALL)
    assert match_toggle is not None
    toggle_body = match_toggle.group(1)
    assert "renderStudioPresetChips" in toggle_body, "togglePresetStatus must call renderStudioPresetChips to sync immediately"
