from pathlib import Path
from app.audio import tts_thai


PRESET_7_SAMPLE = (
    "วัน เสาร์ ที่ 28 พฤศจิกายน พ.ศ. 2569 วิทยาลัยเทคนิคแพร่กำหนดให้มีการประชุมผู้ปกครอง ณ โดมอเนกประสงค์ \n"
    "ภาคเช้าเวลา 8.30 ถึง 11.30 น.\n"
    "ระดับชั้น ปวช.\n"
    "แผนกวิชาช่างยนต์\n"
    "ช่างไฟฟ้ากำลัง\n"
    "ช่างก่อสร้าง\n"
    "เทคนิคคอมพิวเตอร์\n"
    "ปวช. และ ปวส.\n"
    "แผนกวิชาช่างกลโรงงาน\n"
    "เทคนิคการผลิต\n"
    "เทคนิควิศวกรรมสำรวจ\n"
    "อิเล็กทรอนิกส์\n"
    "และสถาปัตยกรรม\n"
    "ภาคบ่ายเวลา 13.00 ถึง 16.00 น.\n"
    "ระดับชั้น ปวส.\n"
    "แผนกวิชาช่างยนต์\n"
    "ช่างไฟฟ้ากำลัง\n"
    "ช่างก่อสร้าง\n"
    "และเทคโนโลยีคอมพิวเตอร์\n"
    "ส่วน นักเรียน นักศึกษา ที่ออกฝึกงานภาคเรียนนี้ไม่ต้องเข้าร่วมประชุม "
    "(ยกเว้น ช่างไฟฟ้ากำลัง(ทวิภาคี) และช่างยนต์(ทวิภาคี) ให้มาประชุมตามปกติ) ขอบคุณค่ะ"
)


def test_prepare_tts_chunks_merges_many_short_lines_and_keeps_explicit_pause():
    chunks = tts_thai.prepare_tts_chunks(PRESET_7_SAMPLE, max_chars=450)
    text_chunks = [v for k, v in chunks if k == "text"]
    assert 1 <= len(text_chunks) <= 3
    assert all(len(c) <= 450 for c in text_chunks)
    assert "ขอบคุณค่ะ" in text_chunks[-1]

    with_pause = tts_thai.prepare_tts_chunks("ประโยคหนึ่ง\n[PAUSE:1.0]\nประโยคสอง", max_chars=450)
    assert ("pause", 1.0) in with_pause


def test_prepare_tts_chunks_splits_very_long_continuous_text():
    long_text = ("ขอเชิญนักเรียนนักศึกษาเข้าร่วมกิจกรรมหน้าเสาธงโดยพร้อมเพรียงกัน " * 40).strip()
    assert len(long_text) > 2000
    chunks = tts_thai.prepare_tts_chunks(long_text, max_chars=450)
    text_chunks = [v for k, v in chunks if k == "text"]
    assert len(text_chunks) >= 5
    assert all(len(c) <= 450 for c in text_chunks)


def test_compute_tts_timeout_scales_for_long_text():
    t_short = tts_thai._compute_tts_timeout("สวัสดีค่ะ")
    t_long = tts_thai._compute_tts_timeout("ทดสอบข้อความยาว " * 250)
    assert t_short >= 45.0
    assert t_long > t_short
    assert t_long <= 300.0


def test_assemble_audio_sequence_handles_many_chunks(tmp_path: Path):
    parts = []
    for i in range(16):
        p = tmp_path / f"part_{i}.wav"
        tts_thai.generate_silence_wav(p, duration=0.1, sample_rate=44100)
        parts.append(p)
    out = tmp_path / "merged.wav"
    ok = tts_thai.assemble_audio_sequence(parts, out, use_loudnorm=False, channels=1, volume_percent=100)
    assert ok is True
    assert tts_thai.validate_wav_file(out, min_size=1000)
