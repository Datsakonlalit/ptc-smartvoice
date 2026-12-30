"""Phase 3 TDD regression tests: Audio/TTS, Preset Pregen & AudioDriver."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import threading
import wave

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.audio import audio_driver, preset_pregen, tts_thai
from app.core import config
from app.db import database


def _write_valid_wav(path: Path, seconds: float = 1.5, sr: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * seconds)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x10\x00" * n)


def test_preset_cache_path_changes_when_master_volume_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p3_vol.db"
    database.init_db(db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")

    preset = {"text": "ทดสอบเปลี่ยนความดังเสียง", "voice": "female", "speed": 1.0, "use_chime": 1, "repeats": 1, "use_outro": 1}
    database.save_app_settings({"master_volume": 80}, db_path=db_file)
    p80 = preset_pregen.resolve_preset_cache_path(preset)

    database.save_app_settings({"master_volume": 100}, db_path=db_file)
    p100 = preset_pregen.resolve_preset_cache_path(preset)

    assert p80 is not None and p100 is not None
    assert p80 != p100, "Preset cache path must update immediately when master_volume changes"


def test_preset_pregen_waiter_marked_error_on_leader_failure_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p3_waiter.db"
    database.init_db(db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")

    p1 = database.create_preset("P1", "ข้อความเดียวกันทดสอบรอ", db_path=db_file)
    p2 = database.create_preset("P2", "ข้อความเดียวกันทดสอบรอ", db_path=db_file)

    async def _run():
        started = asyncio.Event()

        def failing_synth(**kw):
            import time
            time.sleep(0.05)
            raise RuntimeError("TTS boom")

        monkeypatch.setattr(tts_thai, "synthesize_announcement", failing_synth)
        t1 = asyncio.create_task(preset_pregen._synthesize_preset_revision(p1, expected_revision=1, db_path=db_file))
        await asyncio.sleep(0.01)
        t2 = asyncio.create_task(preset_pregen._synthesize_preset_revision(p2, expected_revision=1, db_path=db_file))
        res = await asyncio.gather(t1, t2, return_exceptions=True)
        assert all(isinstance(r, Exception) for r in res)

    asyncio.run(_run())
    p2_after = database.get_preset(p2, db_path=db_file)
    assert p2_after["audio_status"] == "error", f"Waiter stuck in {p2_after['audio_status']} instead of 'error'"


def test_ensure_preset_audio_ready_returns_computed_duration_on_cache_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "p3_dur.db"
    database.init_db(db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")

    pid = database.create_preset("CacheHit", "ทดสอบความยาวแคช", db_path=db_file)
    preset = database.get_preset(pid, db_path=db_file)
    cache_path = preset_pregen.resolve_preset_cache_path(preset)
    assert cache_path is not None
    _write_valid_wav(cache_path, seconds=2.5)

    res = asyncio.run(preset_pregen.ensure_preset_audio_ready(pid, db_path=db_file))
    assert res["audio_duration"] == pytest.approx(2.5, abs=0.05)


def test_pause_tag_preserved_and_clamped_and_num_to_thai_101() -> None:
    assert tts_thai.num_to_thai(101) == "หนึ่งร้อยเอ็ด"

    processed = tts_thai.preprocess_thai_text("สวัสดี [PAUSE:1.5] ทดสอบ [PAUSE:9999] ครับ")
    segs = tts_thai.parse_speech_segments(processed)
    pauses = [val for kind, val in segs if kind == "pause"]
    assert len(pauses) == 2, f"Expected 2 pauses preserved after preprocess_thai_text, got {segs}"
    assert pauses[0] == pytest.approx(1.5)
    assert pauses[1] <= 10.0, f"Unbounded PAUSE duration {pauses[1]} risks OOM!"


def test_multichunk_edge_tts_avoids_double_volume_attenuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_vols: list[int | None] = []

    async def fake_single(text, voice, rate, out_wav, pitch=None):
        _write_valid_wav(out_wav, seconds=0.5)
        return True, False

    def spy_assemble(inputs, output_path, use_loudnorm=True, channels=1, volume_percent=None):
        recorded_vols.append(volume_percent)
        _write_valid_wav(Path(output_path), seconds=1.0)
        return True

    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts_single", fake_single)
    monkeypatch.setattr(tts_thai, "assemble_audio_sequence", spy_assemble)

    out = tmp_path / "multi.wav"
    ok = asyncio.run(tts_thai._synthesize_edge_tts("ประโยคหนึ่ง [PAUSE:0.5] ประโยคสอง", "th-TH-PremwadeeNeural", "+8%", out))
    assert ok is True
    assert recorded_vols == [100], f"Intermediate multi-chunk join must use volume_percent=100, got {recorded_vols}"


def test_silent_validation_failure_unlinks_poisoned_cache_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", cache_dir)
    monkeypatch.setattr(tts_thai, "get_master_volume_percent", lambda: 80)

    def fake_assemble(inputs, output_path, **kw):
        _write_valid_wav(Path(output_path), seconds=1.0)
        return True

    async def fake_edge(text, voice, rate, out_wav, pitch=None):
        _write_valid_wav(out_wav, seconds=1.0)
        return True

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", fake_edge)
    monkeypatch.setattr(tts_thai, "assemble_audio_sequence", fake_assemble)
    monkeypatch.setattr(tts_thai, "check_audio_volume", lambda p: -91.0)

    with pytest.raises(ValueError, match="Pre-Flight Audio Validation FAILED"):
        tts_thai.synthesize_announcement("ข้อความเงียบเสีย", use_chime=False, use_outro=False)

    # No poisoned announcement_*.wav should remain in cache_dir!
    leftovers = list(cache_dir.glob("announcement_*.wav"))
    assert leftovers == [], f"Poisoned silent WAV was left in cache: {leftovers}"


def test_audio_driver_uses_per_playback_stop_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav1 = tmp_path / "w1.wav"
    wav2 = tmp_path / "w2.wav"
    _write_valid_wav(wav1, seconds=0.2)
    _write_valid_wav(wav2, seconds=0.2)

    tokens_seen: list[threading.Event] = []
    drv = audio_driver.AudioDriver()

    def spy_worker(target_file, max_retries, retry_delay_sec, stop_token=None):
        if stop_token is not None:
            tokens_seen.append(stop_token)
        import time
        time.sleep(0.05)

    monkeypatch.setattr(drv, "_playback_worker", spy_worker)
    drv.play_wav(wav1)
    drv.play_wav(wav2)
    import time
    time.sleep(0.08)

    assert len(tokens_seen) == 2, "play_wav must pass a dedicated stop_token per playback worker"
    assert tokens_seen[0] is not tokens_seen[1]
    assert tokens_seen[0].is_set() is True, "First worker's stop_token must remain set when second playback starts"
