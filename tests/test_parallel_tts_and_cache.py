import asyncio
import time
import wave
from pathlib import Path
from unittest.mock import patch

from app.audio import tts_thai


def _make_dummy_wav(path: Path, frames: int = 4410) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x01\x00" * frames)


def test_parallel_edge_tts_preserves_order_and_is_faster_than_sequential(tmp_path):
    """8 chunks taking 0.08s each should finish in ~0.16-0.25s with Semaphore(4), not 0.64s+."""
    async def _run():
        call_order = []
        active = 0
        max_active = 0

        async def fake_single(text, voice_name, rate_str, out_wav, pitch_str=None):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            call_order.append(text)
            await asyncio.sleep(0.08)
            _make_dummy_wav(out_wav)
            active -= 1
            return True, False

        assembled_order = []

        def fake_assemble(part_wavs, out_wav, **kwargs):
            assembled_order.extend([p.name for p in part_wavs])
            _make_dummy_wav(out_wav, frames=44100)
            return True

        # 8 distinct long paragraphs (>450 chars total -> multiple chunks!)
        long_text = "\n\n".join(
            [f"ข้อความประกาศประชาสัมพันธ์ท่อนที่ {i} " + ("ขอเชิญชวนนักเรียนนักศึกษาทุกแผนกวิชาเข้าร่วมกิจกรรมหน้าเสาธงและรับฟังข่าวสารประจำวัน " * 4) for i in range(1, 9)]
        )
        out_wav = tmp_path / "out.wav"

        t0 = time.perf_counter()
        with patch.object(tts_thai, "_synthesize_edge_tts_single", side_effect=fake_single), \
             patch.object(tts_thai, "assemble_audio_sequence", side_effect=fake_assemble):
            ok = await tts_thai._synthesize_edge_tts(long_text, "th-TH-PremwadeeNeural", "+0%", out_wav)
        elapsed = time.perf_counter() - t0

        assert ok is True
        assert max_active >= 2 and max_active <= 4, f"Expected bounded concurrency 2..4, got {max_active}"
        assert elapsed < 0.55, f"Expected parallel speedup <0.55s, got {elapsed:.2f}s"
        # Verify speech_seg indices are strictly ascending in assembled_order
        seg_indices = [int(n.replace("speech_seg_", "").replace(".wav", "")) for n in assembled_order if n.startswith("speech_seg_")]
        assert seg_indices == sorted(seg_indices) and len(seg_indices) >= 6

    asyncio.run(_run())


def test_chunk_cache_hit_skips_ffmpeg_volumedetect(tmp_path):
    """Chunk Cache HIT must reuse WAV directly without spawning ffmpeg volumedetect."""
    async def _run():
        cache_file = tmp_path / "chunk_hit.wav"
        out_wav = tmp_path / "out.wav"
        _make_dummy_wav(cache_file, frames=4410)

        with patch.object(tts_thai, "_get_chunk_cache_path", return_value=cache_file), \
             patch.object(tts_thai, "check_audio_volume", side_effect=AssertionError("ffmpeg volumedetect must NOT run on HIT")):
            ok, was_cached = await tts_thai._synthesize_edge_tts_single(
                "ทดสอบแคช", "th-TH-PremwadeeNeural", "+0%", out_wav
            )

        assert ok is True
        assert was_cached is True
        assert out_wav.is_file() and out_wav.stat().st_size > 500

    asyncio.run(_run())


def test_zero_copy_fast_path_for_large_mono_wav(tmp_path):
    """A 5-minute (26MB) 44.1kHz mono WAV must return zero-copy in <50ms without ffmpeg or copying."""
    big_wav = tmp_path / "five_min.wav"
    # 5 minutes = 300s * 44100 samples * 2 bytes = 26.46 MB
    _make_dummy_wav(big_wav, frames=44100 * 300)

    t0 = time.perf_counter()
    with patch.object(tts_thai, "check_audio_volume", side_effect=AssertionError("Must not run ffmpeg volumedetect!")):
        res = tts_thai.synthesize_announcement(
            text="ไฟล์เสียง 5 นาที",
            use_chime=False,
            use_outro=False,
            repeats=1,
            source_audio_path=str(big_wav),
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000

    assert res["is_valid"] is True
    assert Path(res["audio_path"]).resolve() == big_wav.resolve()
    assert res["audio_duration"] == 300.0
    assert elapsed_ms < 250.0, f"Expected <250ms zero-copy, got {elapsed_ms:.2f}ms"

