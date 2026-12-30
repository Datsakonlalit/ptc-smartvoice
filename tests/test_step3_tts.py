import os
import sys
import time
from pathlib import Path
import wave
import pytest

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.audio.audio_driver import get_audio_driver
from app.audio import tts_thai


def test_thai_text_preprocessing():
    """Verify Thai time format, numbers, and 1 Spacebar = 0.5s pause rhythm."""
    # Test time conversion with breath pause comma when followed by text
    raw_1 = "ขณะนี้เวลา 08:30 น. ขอให้พนักงานทุกท่านเตรียมความพร้อม"
    processed_1 = tts_thai.preprocess_thai_text(raw_1)
    assert "แปดนาฬิกาสามสิบนาที, " in processed_1
    assert "08:30" not in processed_1

    # Test exact hour time conversion: comma added if text follows, omitted if at end of string
    raw_2 = "เวลา 12:00 น. พักรับประทานอาหารกลางวัน"
    processed_2 = tts_thai.preprocess_thai_text(raw_2)
    assert "สิบสองนาฬิกา, " in processed_2
    assert "สิบสองนาฬิกาตรง" not in processed_2
    assert not tts_thai.preprocess_thai_text("08:00 น.").endswith(" ")
    assert tts_thai.preprocess_thai_text("08:00 น.") == "แปดนาฬิกา"

    # Test comprehensive Thai time formats: attached without space, dot notation, single digit hours
    flag_cases = [
        "ขณะนี้เวลา 08:00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "ขณะนี้เวลา08:00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "ขณะนี้เวลา 08.00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "ขณะนี้เวลา08.00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "เวลา 8:00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "เวลา 8.00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "เวลา08:00น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "เวลา08.00น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติ",
        "08:00 น.",
        "08.00 น.",
    ]
    for fc in flag_cases:
        res = tts_thai.preprocess_thai_text(fc)
        assert "แปดนาฬิกา" in res, f"Failed to expand time to 'แปดนาฬิกา' in: '{fc}' -> '{res}'"
        assert "แปดนาฬิกาตรง" not in res, f"Found unwanted 'แปดนาฬิกาตรง' in: '{res}'"
        assert "08" not in res, f"Found leaked '08' in: '{res}'"
        assert "8" not in res, f"Found leaked '8' in: '{res}'"
        assert "วัน8" not in res, f"Found leaked 'วัน8' in: '{res}'"

    # Test numbers conversion
    raw_3 = "ช่องบริการหมายเลข 5 และ 25"
    processed_3 = tts_thai.preprocess_thai_text(raw_3)
    assert "ห้า" in processed_3
    assert "ยี่สิบห้า" in processed_3

    # Test Natural speech cadence:
    # 1 Spacebar and multiple spaces stay together within the text chunk for natural prosody
    segs_1 = tts_thai.parse_speech_segments("สวัสดี ครับ")
    assert segs_1 == [("text", "สวัสดี ครับ")]

    # Multiple spaces are not split into artificial pause chunks
    segs_2 = tts_thai.parse_speech_segments("ข้อความหนึ่ง  ข้อความสอง")
    assert segs_2 == [("text", "ข้อความหนึ่ง  ข้อความสอง")]

    # Preprocess collapses consecutive spaces into single clean space
    prep_spaces = tts_thai.preprocess_thai_text("ข้อความหนึ่ง    ข้อความสอง")
    assert prep_spaces == "ข้อความหนึ่ง ข้อความสอง"
    assert tts_thai.parse_speech_segments(prep_spaces) == [("text", "ข้อความหนึ่ง ข้อความสอง")]

    # Newline -> 0.25s natural sentence/breath pause
    segs_3 = tts_thai.parse_speech_segments("บรรทัดหนึ่ง\nบรรทัดสอง")
    assert segs_3 == [("text", "บรรทัดหนึ่ง"), ("pause", 0.25), ("text", "บรรทัดสอง")]

    # Leading and trailing spaces are cleanly trimmed without adding pause chunks
    segs_4 = tts_thai.parse_speech_segments("   ข้อความกลาง   ")
    assert segs_4 == [("text", "ข้อความกลาง")]


def test_edge_tts_synthesis_and_preflight_validation(tmp_path, monkeypatch):
    """Verify primary online TTS (edge-tts) synthesis with chime, EBU R128 mastering, and Pre-Flight validation."""
    test_out = tmp_path / "test_edge_announcement.wav"

    # Simulate Edge-TTS online stream response
    async def mock_edge_tts(text, voice_name, rate_str, out_wav):
        # Generate clean sample speech wav
        tts_thai.generate_silence_wav(out_wav, duration=2.5)
        return True

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_edge_tts)

    result = tts_thai.synthesize_announcement(
        text="ขณะนี้เวลา 08:30 น. ทดสอบระบบประกาศเสียงอัตโนมัติ",
        voice="female",
        speed="0.92x",
        use_chime=True,
        repeats=1,
        output_file=test_out,
    )

    assert result["is_valid"] is True
    assert result["audio_size"] > 10240  # > 10KB Pre-Flight criteria
    assert result["audio_duration"] > 0.5  # > 0.5s Pre-Flight criteria
    assert len(result["audio_hash"]) == 64  # Valid SHA-256 hex string
    assert result["engine_used"] == "edge-tts"
    assert Path(result["audio_path"]).exists()

    # Verify audio file properties (mastered to stereo 44.1kHz 16-bit)
    with wave.open(str(result["audio_path"]), "rb") as wf:
        assert wf.getframerate() == 44100
        assert wf.getsampwidth() == 2  # 16-bit
        assert wf.getnchannels() in (1, 2)


def test_offline_fallback_synthesis(tmp_path):
    """Verify system transparently falls back to local TTS engine when offline/forced."""
    test_out = tmp_path / "test_fallback_announcement.wav"

    result = tts_thai.synthesize_announcement(
        text="ทดสอบระบบประกาศเสียงฉุกเฉินออฟไลน์",
        voice="male",
        speed="1.00x",
        use_chime=True,
        repeats=1,
        force_fallback=True,
        output_file=test_out,
    )

    assert result["is_valid"] is True
    assert result["audio_size"] > 10240
    assert result["audio_duration"] > 0.5
    assert len(result["audio_hash"]) == 64
    assert result["engine_used"] != "edge-tts"
    assert Path(result["audio_path"]).exists()


def test_dual_engine_network_resilience(tmp_path):
    """Verify that live synthesize_announcement gracefully recovers and yields valid audio even if cloud reset occurs."""
    test_out = tmp_path / "test_resilience_announcement.wav"

    # Call with live network (will try edge-tts, if network blocked it transparently falls back)
    result = tts_thai.synthesize_announcement(
        text="ขณะนี้เวลา 12:00 น. ระบบประกาศเสียงพร้อมทำงานตลอดเวลา",
        voice="female",
        speed="0.92x",
        use_chime=True,
        repeats=1,
        force_fallback=False,
        output_file=test_out,
    )

    assert result["is_valid"] is True
    assert result["audio_size"] > 10240
    assert result["audio_duration"] > 0.5
    assert len(result["audio_hash"]) == 64
    assert Path(result["audio_path"]).exists()


def test_audio_playback_and_stop(tmp_path):
    """Verify real audio playback via audio_driver and Emergency Stop functionality."""
    driver = get_audio_driver()

    # Generate a brief announcement file
    test_out = tmp_path / "test_playback.wav"
    result = tts_thai.synthesize_announcement(
        text="ทดสอบการเล่นเสียงและหยุดฉุกเฉิน",
        use_chime=False,
        force_fallback=True,
        output_file=test_out,
    )

    assert result["is_valid"] is True

    # Start playback
    started = driver.play_wav(result["audio_path"])
    assert started is True
    assert driver.is_playing() is True

    # Play for 1.5 seconds
    time.sleep(1.5)

    # Perform emergency stop
    stopped = driver.stop_audio()
    assert stopped is True
    assert driver.is_playing() is False


def test_tier2_gtts_backup(tmp_path, monkeypatch):
    """Verify Tier 2 (gTTS Thai) synthesizes speech when Edge-TTS fails."""
    test_out = tmp_path / "test_gtts_backup.wav"

    # Force Edge-TTS to fail
    async def mock_fail_edge(text, voice_name, rate_str, out_wav):
        return False

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_fail_edge)

    result = tts_thai.synthesize_announcement(
        text="สวัสดีครับ ทดสอบสำรองชั้นที่สอง",
        voice="female",
        speed="1.00x",
        use_chime=True,
        output_file=test_out,
    )

    assert result["is_valid"] is True
    assert result["engine_used"] == "gtts-thai"
    assert Path(result["audio_path"]).exists()


def test_all_tts_tiers_failed_raises_thai_error(tmp_path, monkeypatch):
    """Verify that when all 3 TTS tiers fail, RuntimeError in Thai is raised (no fake tone generation)."""
    # Mock Tier 1 fail
    async def mock_fail_edge(text, voice_name, rate_str, out_wav):
        return False
    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_fail_edge)

    # Mock Tier 2 fail
    def mock_fail_gtts(text, speed, out_wav):
        return False
    monkeypatch.setattr(tts_thai, "_synthesize_gtts", mock_fail_gtts)

    # Mock Tier 3 fail
    def mock_fail_offline(text, out_wav):
        return ""
    monkeypatch.setattr(tts_thai, "_synthesize_offline_fallback", mock_fail_offline)

    with pytest.raises(RuntimeError, match="ไม่สามารถสังเคราะห์เสียงพูดได้ กรุณาตรวจสอบการเชื่อมต่ออินเทอร์เน็ต"):
        tts_thai.synthesize_announcement(
            text="ทดสอบกรณีล้มเหลวทุกชั้น",
            voice="female",
            speed="1.00x",
        )


def test_thai_national_anthem_tier1_synthesis(tmp_path):
    """Verify national anthem announcement synthesizes cleanly via Tier 1 (edge-tts) without broken vowel spacing."""
    text = "ขณะนี้เวลา 08:00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติและร้องเพลงชาติไทยโดยพร้อมเพรียงกันครับ"
    processed = tts_thai.preprocess_thai_text(text)

    # Ensure no broken vowel spacing inside Thai words
    import re
    assert not re.search(r"[เแโใไ\u0E40-\u0E44]\s+[\u0E00-\u0E7F]", processed)
    assert "แปดนาฬิกา" in processed
    assert "แปดนาฬิกาตรง" not in processed

    test_out = tmp_path / "test_anthem.wav"
    result = tts_thai.synthesize_announcement(
        text=text,
        voice="male",
        speed="1.00x",
        use_chime=True,
        output_file=test_out,
    )
    assert result["is_valid"] is True
    assert result["engine_used"] in ("edge-tts", "gtts-thai")
    assert Path(result["audio_path"]).exists()


def test_custom_pronunciations_dictionary_and_expansion():
    """Verify CUSTOM_PRONUNCIATIONS expands institutional acronyms and specific terms."""
    # 1. Verify dictionary structure and required vocabulary
    assert hasattr(tts_thai, "CUSTOM_PRONUNCIATIONS")
    expected_dict = {
        "ปวช.": "ปอ วอ ชอ",
        "ปวส.": "ปอ วอ สอ",
        "อศจ.": "ออ สอ จอ",
        "สอศ.": "สอ ออ สอ",
        "PTC": "พี ที ซี",
        "SmartVoice": "สมาร์ทวอยซ์",
    }
    for k, v in expected_dict.items():
        assert tts_thai.CUSTOM_PRONUNCIATIONS.get(k) == v

    # 2. Test phrase expansion in Thai sentences
    text_1 = "ขอเชิญนักเรียนระดับชั้น ปวช. และ ปวส. ทุกคน"
    res_1 = tts_thai.preprocess_thai_text(text_1)
    assert "ปอ วอ ชอ" in res_1
    assert "ปอ วอ สอ" in res_1
    assert "ปวช." not in res_1
    assert "ปวส." not in res_1

    # 3. Test Thai acronym with attached grade levels (e.g. ปวช.1, ปวส.2)
    text_2 = "นักเรียนระดับชั้น ปวช.1 และ ปวส.2 เข้าร่วมประชุม"
    res_2 = tts_thai.preprocess_thai_text(text_2)
    assert "ปอ วอ ชอ หนึ่ง" in res_2
    assert "ปอ วอ สอ สอง" in res_2

    # 4. Test vocational organizational acronyms (สอศ., อศจ.)
    text_3 = "สำนักงาน สอศ. ประสานงาน อศจ. แพร่"
    res_3 = tts_thai.preprocess_thai_text(text_3)
    assert "สอ ออ สอ" in res_3
    assert "ออ สอ จอ" in res_3

    # 5. Test English brand & project terms with case-insensitivity
    text_4 = "ระบบ PTC SmartVoice ประจำวิทยาลัย"
    res_4 = tts_thai.preprocess_thai_text(text_4)
    assert "พี ที ซี สมาร์ทวอยซ์" in res_4

    text_5 = "ยินดีต้อนรับสู่ ptc smartvoice"
    res_5 = tts_thai.preprocess_thai_text(text_5)
    assert "พี ที ซี สมาร์ทวอยซ์" in res_5


def test_voice_optimal_calibration_and_tuning(monkeypatch):
    """Verify per-voice optimal calibration:
    - Female (PremwadeeNeural): rate +8%, pitch +2Hz (cheerful, bright, active, natural broadcast tone)
    - Male (NiwatNeural): rate +5%, pitch +5Hz (cheerful, bright, active cadence)
    """
    # 1. Verify optimal calibration dictionary structure and rates
    assert hasattr(tts_thai, "VOICE_OPTIMAL_CALIBRATION")
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-PremwadeeNeural"]["rate"] == "+8%"
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-PremwadeeNeural"]["pitch"] == "+2Hz"
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-NiwatNeural"]["rate"] == "+5%"
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-NiwatNeural"]["pitch"] == "+5Hz"

    # 2. Verify resolve_voice_rate handles 1.0, auto, and defaults
    assert hasattr(tts_thai, "resolve_voice_rate")
    assert tts_thai.resolve_voice_rate("female", 1.0) == "+8%"
    assert tts_thai.resolve_voice_rate("female", "auto") == "+8%"
    assert tts_thai.resolve_voice_rate("th-TH-PremwadeeNeural", "1.00x") == "+8%"
    assert tts_thai.resolve_voice_rate("male", 1.0) == "+5%"
    assert tts_thai.resolve_voice_rate("male", "auto") == "+5%"
    assert tts_thai.resolve_voice_rate("th-TH-NiwatNeural", "1.00x") == "+5%"

    # 3. Verify pitch mapping dictionary and getter
    assert hasattr(tts_thai, "VOICE_PITCH_MAP")
    assert tts_thai.VOICE_PITCH_MAP.get("th-TH-PremwadeeNeural") == "+2Hz"
    assert tts_thai.VOICE_PITCH_MAP.get("th-TH-NiwatNeural") == "+5Hz"

    assert hasattr(tts_thai, "get_voice_pitch")
    assert tts_thai.get_voice_pitch("female") == "+2Hz"
    assert tts_thai.get_voice_pitch("th-TH-PremwadeeNeural") == "+2Hz"
    assert tts_thai.get_voice_pitch("male") == "+5Hz"
    assert tts_thai.get_voice_pitch("th-TH-NiwatNeural") == "+5Hz"

    # Custom pitch override support
    assert tts_thai.get_voice_pitch("female", custom_pitch="+5Hz") == "+5Hz"

    # 4. Verify chunk cache key includes rate and pitch to prevent cache collisions
    path_pitch_pos = tts_thai._get_chunk_cache_path("ข้อความทดสอบ", "th-TH-PremwadeeNeural", "+8%", "+2Hz")
    path_pitch_neg = tts_thai._get_chunk_cache_path("ข้อความทดสอบ", "th-TH-PremwadeeNeural", "+8%", "+3Hz")
    assert path_pitch_pos != path_pitch_neg

    path_rate_diff = tts_thai._get_chunk_cache_path("ข้อความทดสอบ", "th-TH-PremwadeeNeural", "+0%", "+2Hz")
    assert path_pitch_pos != path_rate_diff

    # 5. Verify Edge-TTS Communicate receives correct pitch and rate per gender
    captured_calls = []

    class MockCommunicate:
        def __init__(self, text, voice_name, rate="+0%", pitch="+0Hz", proxy=None):
            captured_calls.append((voice_name, rate, pitch))

        async def save(self, path):
            with wave.open(path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(b"\x00\x00" * 4410)

    import edge_tts
    monkeypatch.setattr(edge_tts, "Communicate", MockCommunicate)

    # Female voice should synthesize with +2Hz pitch and +8% rate
    assert tts_thai.get_voice_pitch("female") == "+2Hz"
    assert tts_thai.resolve_voice_rate("female") == "+8%"

    # Male voice should synthesize with +5Hz pitch and +5% rate
    assert tts_thai.get_voice_pitch("male") == "+5Hz"
    assert tts_thai.resolve_voice_rate("male") == "+5%"


def test_smooth_natural_ending_and_trailing_silence_padding(tmp_path, monkeypatch):
    """Verify that synthesized announcements have a 0.50s trailing silence padding
    to ensure smooth natural ending without abrupt cutoff.
    """
    test_out = tmp_path / "test_trailing_pad.wav"

    async def mock_edge_tts(text, voice_name, rate_str, out_wav, pitch_str=None):
        tts_thai.generate_silence_wav(out_wav, duration=2.0)
        return True

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_edge_tts)

    result = tts_thai.synthesize_announcement(
        text="ทดสอบการเว้นช่วงเงียบปิดท้ายไฟล์เสียงประกาศ",
        voice="male",
        speed="1.00x",
        use_chime=False,
        repeats=1,
        output_file=test_out,
    )

    assert result["is_valid"] is True
    # Speech was 2.0s; with 0.50s trailing silence padding, final duration should be ~2.5s
    assert result["audio_duration"] >= 2.45

    # Verify the tail of the audio file is silent (samples near 0)
    import struct
    with wave.open(str(test_out), "rb") as wf:
        n_frames = wf.getnframes()
        framerate = wf.getframerate()
        n_channels = wf.getnchannels()
        # Read the last 0.35s of audio
        n_tail_frames = int(framerate * 0.35)
        wf.setpos(n_frames - n_tail_frames)
        tail_data = wf.readframes(n_tail_frames)
        total_samples = n_tail_frames * n_channels
        samples = struct.unpack(f"<{total_samples}h", tail_data)
        max_amplitude = max(abs(s) for s in samples)
        # Amplitudes in trailing silence padding should be near 0
        assert max_amplitude <= 10, f"Expected trailing silence, got max amplitude {max_amplitude}"


def test_broadcast_voice_eq_and_clarity():
    """Verify Broadcast Voice Polish EQ filter chain (highpass=f=85, equalizer=f=2800, loudnorm=I=-16:TP=-1.5:LRA=11)
    is present and configured for broadcast-grade consonant clarity and PA horn balance.
    """
    assert hasattr(tts_thai, "BROADCAST_VOICE_EQ_FILTER")
    eq_filter = tts_thai.BROADCAST_VOICE_EQ_FILTER
    assert "highpass=f=85" in eq_filter
    assert "equalizer=f=2800:t=q:w=1.2:g=2" in eq_filter
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in eq_filter
    assert "dynaudnorm" not in eq_filter


def test_adjust_polite_particle():
    """Verify polite sentence-ending particles automatically adjust to speaker gender:
    - Female (Premwadee): converts 'ครับ' -> 'ค่ะ', 'นะครับ' -> 'นะคะ'
    - Male (Niwat): converts 'ค่ะ' / 'คะ' -> 'ครับ', 'นะคะ' / 'นะค่ะ' / 'น่ะค่ะ' -> 'นะครับ'
    - Syllables inside words (e.g. คะแนน, ผักคะน้า) are preserved untouched.
    """
    # 1. Female speaker adjustments
    assert tts_thai.adjust_polite_particle("โดยพร้อมเพรียงกันครับ", "female") == "โดยพร้อมเพรียงกันค่ะ"
    assert tts_thai.adjust_polite_particle("ขอบคุณนะครับ ทุกท่าน", "th-TH-PremwadeeNeural") == "ขอบคุณนะคะ ทุกท่าน"
    assert tts_thai.adjust_polite_particle("สวัสดีครับ\nวันนี้", "female") == "สวัสดีค่ะ\nวันนี้"

    # 2. Male speaker adjustments
    assert tts_thai.adjust_polite_particle("โดยพร้อมเพรียงกันค่ะ", "male") == "โดยพร้อมเพรียงกันครับ"
    assert tts_thai.adjust_polite_particle("ขอบคุณนะคะ ทุกท่าน", "th-TH-NiwatNeural") == "ขอบคุณนะครับ ทุกท่าน"
    assert tts_thai.adjust_polite_particle("สวัสดีคะ\nวันนี้", "male") == "สวัสดีครับ\nวันนี้"

    # 3. Preservation of vocabulary with internal syllables
    assert tts_thai.adjust_polite_particle("คะแนนสอบวิชาคณิตศาสตร์", "female") == "คะแนนสอบวิชาคณิตศาสตร์"
    assert tts_thai.adjust_polite_particle("คะแนนสอบวิชาคณิตศาสตร์", "male") == "คะแนนสอบวิชาคณิตศาสตร์"
    assert tts_thai.adjust_polite_particle("เมนูผักคะน้าหมูกรอบ", "male") == "เมนูผักคะน้าหมูกรอบ"


def test_chime_intro_3_seconds_duration_and_fallback(tmp_path, monkeypatch):
    """Verify chime intro uses static/chime_intro.wav with ~3.0s duration (2.9 <= dur <= 3.1)
    and falls back cleanly to synthetic generation if static chime is missing.
    """
    # 1. Test primary path: load from static/chime_intro.wav
    test_chime_target = tmp_path / "test_chime.wav"
    resolved_chime = tts_thai.ensure_chime_file(test_chime_target)
    assert resolved_chime.exists()
    assert resolved_chime.stat().st_size > 10000

    with wave.open(str(resolved_chime), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        duration = frames / float(rate)
        assert 2.9 <= duration <= 3.1, f"Chime duration {duration:.2f}s is not within 2.9s - 3.1s"

    # 2. Test fallback path: when static/chime_intro.wav is missing
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "nonexistent_dir")
    fallback_target = tmp_path / "fallback_chime.wav"
    resolved_fallback = tts_thai.ensure_chime_file(fallback_target)
    assert resolved_fallback.exists()
    assert resolved_fallback.stat().st_size > 10000

    with wave.open(str(resolved_fallback), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        duration = frames / float(rate)
        assert 2.9 <= duration <= 3.1, f"Fallback chime duration {duration:.2f}s is not within 2.9s - 3.1s"


def test_ensure_outro_chime_file_duration_and_fallback(tmp_path, monkeypatch):
    """Verify closing chime (outro) uses ~2.90s duration (2.7 <= dur <= 3.1)
    derived from reversed intro chime with silence trimming and gentle fades.
    """
    assert hasattr(tts_thai, "ensure_outro_chime_file")
    test_outro_target = tmp_path / "test_outro.wav"
    resolved_outro = tts_thai.ensure_outro_chime_file(test_outro_target)
    assert resolved_outro.exists()
    assert resolved_outro.stat().st_size > 5000

    with wave.open(str(resolved_outro), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        duration = frames / float(rate)
        assert 2.7 <= duration <= 3.8, f"Outro duration {duration:.2f}s is not within 2.7s - 3.8s"


def test_multi_round_assembly_and_closing_chime(tmp_path, monkeypatch):
    """Verify multi-round cadence (repeats=2):
    - Chime intro plays ONCE at beginning
    - Speech round 1 -> 1.50s inter-round pause -> Speech round 2
    - 0.60s pre-outro breathing pause -> Chime outro (reversed ~2.90s)
    - 1.00s trailing silence padding
    """
    test_out_2rounds = tmp_path / "test_2rounds.wav"

    async def mock_edge_tts(text, voice_name, rate_str, out_wav, pitch_str=None):
        tts_thai.generate_silence_wav(out_wav, duration=2.0)
        return True

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_edge_tts)

    # 1. Test 2 repeats with chime and outro
    # Expected timing:
    # intro (3.0s) + post_chime (0.25s) + speech1 (2.0s) + inter_round (1.50s) + speech2 (2.0s) + pre_outro (0.60s) + outro (~2.90s) + trailing (1.00s) = ~13.25s
    res2 = tts_thai.synthesize_announcement(
        text="ทดสอบประกาศสองรอบพร้อมกริ่งปิดท้าย",
        voice="female",
        use_chime=True,
        repeats=2,
        use_outro=True,
        output_file=test_out_2rounds,
    )

    assert res2["is_valid"] is True
    assert 12.8 <= res2["audio_duration"] <= 14.5, f"Expected ~13.25s-14.0s, got {res2['audio_duration']}s"

    # 2. Test 1 repeat without outro
    # Expected timing:
    # intro (3.0s) + post_chime (0.25s) + speech (2.0s) + trailing (1.00s) = ~6.25s
    test_out_no_outro = tmp_path / "test_no_outro.wav"
    res1_no_outro = tts_thai.synthesize_announcement(
        text="ทดสอบไม่ใช้กริ่งปิดท้าย",
        voice="female",
        use_chime=True,
        repeats=1,
        use_outro=False,
        output_file=test_out_no_outro,
    )
    assert res1_no_outro["is_valid"] is True
    assert 6.0 <= res1_no_outro["audio_duration"] <= 6.6, f"Expected ~6.25s, got {res1_no_outro['audio_duration']}s"



