"""Unit tests for Audio Integrity, Atomic Caching, and ALSA Device Auto-Discovery.

Covers:
1. Atomic File Write for audio caching:
   - Validating WAV header and minimum size (> 44 bytes).
   - Atomic replacement via `os.replace` so power loss never corrupts cache files.
   - Self-healing recovery when corrupted cache files exist.
2. ALSA Device Auto-Discovery (`aplay -l` parser):
   - Correct parsing of 3.5mm onboard codec (Codec, audiocodec, sun8i-codec) and USB Audio (CM108, USB Audio Device).
   - Correct resolution even when ALSA Card IDs shift on Orange Pi reboot.
   - Fallback hierarchy (3.5mm onboard codec -> USB Audio -> default).
3. Non-blocking Auto-Retry on busy audio device:
   - Verification that `play_wav` returns immediately (< 50ms) without hanging main loop.
   - Automatic retry loop in background daemon thread when device is busy.
   - Instant termination upon `stop_audio()`.
4. Consistency of audio generation:
   - PremwadeeNeural / NiwatNeural calibration.
   - 1-3 rounds, inter-round pause 1.50s, intro chime 3.0s, outro chime, trailing silence 1.00s.
   - Broadcast EQ and EBU R128 loudnorm filters.
"""

import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch
import wave
import pytest

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.audio import audio_driver
from app.hardware import hal
from app.audio import tts_thai


# Sample `aplay -l` outputs from real Orange Pi PC Plus and Armbian environments
APLAY_OUTPUT_STANDARD = """**** List of PLAYBACK Hardware Devices ****
card 0: Codec [H3 Audio Codec], device 0: CDC PCM Codec-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 2: sndhdmi [sndhdmi], device 0: SUNXI-HDMIAUDIO sndhdmi-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_OUTPUT_REBOOT_SHIFTED = """**** List of PLAYBACK Hardware Devices ****
card 0: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: audiocodec [audiocodec], device 0: CDC PCM Codec-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 2: sndhdmi [sndhdmi], device 0: SUNXI-HDMIAUDIO sndhdmi-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_OUTPUT_ARMBIAN_SUN8I = """**** List of PLAYBACK Hardware Devices ****
card 0: sun8icodec [sun8i-codec], device 0: CDC PCM Codec-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: CM108 [USB PnP Sound Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_OUTPUT_ONLY_USB = """**** List of PLAYBACK Hardware Devices ****
card 0: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: sndhdmi [sndhdmi], device 0: SUNXI-HDMIAUDIO sndhdmi-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_OUTPUT_ONLY_ONBOARD = """**** List of PLAYBACK Hardware Devices ****
card 0: Codec [H3 Audio Codec], device 0: CDC PCM Codec-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_OUTPUT_ONLY_HDMI = """**** List of PLAYBACK Hardware Devices ****
card 0: sndhdmi [sndhdmi], device 0: SUNXI-HDMIAUDIO sndhdmi-0 []
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""


def _create_sample_wav(file_path: Path, duration: float = 0.5, rate: int = 44100) -> Path:
    """Helper to create a valid minimal WAV file."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    num_samples = int(duration * rate)
    data = b"\x00\x00" * num_samples
    with wave.open(str(file_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data)
    return file_path


# =====================================================================
# 1. Atomic File Write & WAV Integrity Tests
# =====================================================================

def test_validate_wav_file_valid_and_invalid(tmp_path):
    """Verify validate_wav_file accurately accepts valid WAVs and rejects truncated/corrupt files."""
    valid_wav = tmp_path / "valid.wav"
    _create_sample_wav(valid_wav, duration=0.2)
    assert tts_thai.validate_wav_file(valid_wav, min_size=44) is True
    assert audio_driver.validate_wav_file(valid_wav, min_size=44) is True

    # 1. Non-existent file
    assert tts_thai.validate_wav_file(tmp_path / "nonexistent.wav") is False

    # 2. Truncated file (< 44 bytes)
    truncated_wav = tmp_path / "truncated.wav"
    truncated_wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    assert truncated_wav.stat().st_size < 44
    assert tts_thai.validate_wav_file(truncated_wav, min_size=44) is False

    # 3. Bad header (text file disguised as wav)
    fake_wav = tmp_path / "fake.wav"
    fake_wav.write_bytes(b"This is just a plain text file that has more than forty-four bytes!")
    assert fake_wav.stat().st_size >= 44
    assert tts_thai.validate_wav_file(fake_wav, min_size=44) is False

    # 4. Partial RIFF without WAVE tag
    bad_riff = tmp_path / "bad_riff.wav"
    bad_riff.write_bytes(b"RIFF" + b"\x00" * 40 + b"DATA")
    assert tts_thai.validate_wav_file(bad_riff, min_size=44) is False


def test_atomic_replace_wav_success(tmp_path):
    """Verify atomic_replace_wav validates temporary file and atomically replaces destination."""
    tmp_file = tmp_path / "sound.tmp"
    dst_file = tmp_path / "sound.wav"

    _create_sample_wav(tmp_file, duration=0.5)
    assert tmp_file.exists()
    assert not dst_file.exists()

    success = tts_thai.atomic_replace_wav(tmp_file, dst_file, min_size=44)
    assert success is True
    assert dst_file.exists()
    assert not tmp_file.exists()
    assert tts_thai.validate_wav_file(dst_file, min_size=44) is True


def test_atomic_replace_wav_prevents_corrupt_overwrite(tmp_path):
    """Verify that if sudden power loss or failure corrupts the .tmp file,
    the destination file is NEVER overwritten with bad data.
    """
    dst_file = tmp_path / "precious_cache.wav"
    _create_sample_wav(dst_file, duration=1.0)
    original_size = dst_file.stat().st_size

    # Simulated corrupt temporary file (incomplete write during power loss)
    tmp_file = tmp_path / "power_loss_broken.tmp"
    tmp_file.write_bytes(b"RIFF\x12\x00\x00\x00BROKEN")

    success = tts_thai.atomic_replace_wav(tmp_file, dst_file, min_size=44)
    assert success is False
    # The broken temporary file must be unlinked/removed
    assert not tmp_file.exists()
    # The original destination cache file must remain intact and untouched
    assert dst_file.exists()
    assert dst_file.stat().st_size == original_size
    assert tts_thai.validate_wav_file(dst_file, min_size=44) is True


def test_generate_zero_pcm_wav_atomic(tmp_path):
    """Verify generate_zero_pcm_wav creates valid 16-bit 44.1kHz mono WAV atomically."""
    out_zero = tmp_path / "zero_test.wav"
    audio_driver.generate_zero_pcm_wav(out_zero, duration=0.5)

    assert out_zero.exists()
    assert audio_driver.validate_wav_file(out_zero, min_size=44) is True

    with wave.open(str(out_zero), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 44100
        frames = wf.readframes(wf.getnframes())
        assert set(frames) == {0}


def test_corrupt_cache_file_self_healing(tmp_path, monkeypatch):
    """Verify that if an existing announcement cache file is corrupt on disk,
    synthesize_announcement detects it, purges the corrupted file, and rebuilds cleanly.
    """
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")
    config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    test_out = tmp_path / "cache" / "corrupted_target.wav"
    # Write a corrupt file > 10KB so it passes the size check but fails WAV validation
    test_out.write_bytes(b"\x00" * 15000)
    assert test_out.exists()
    assert not tts_thai.validate_wav_file(test_out)

    async def mock_edge_tts(text, voice_name, rate_str, out_wav, pitch_str=None):
        tts_thai.generate_silence_wav(out_wav, duration=1.0)
        return True

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", mock_edge_tts)

    result = tts_thai.synthesize_announcement(
        text="ทดสอบการกู้คืนไฟล์แคชที่เสียหาย",
        voice="female",
        output_file=test_out,
    )

    assert result["is_valid"] is True
    assert test_out.exists()
    assert tts_thai.validate_wav_file(test_out, min_size=10240) is True


# =====================================================================
# 2. ALSA Device Auto-Discovery Tests
# =====================================================================

def test_parse_aplay_l_standard_and_shifted():
    """Verify parse_aplay_l parses cards, detects onboard codec, USB audio, and HDMI accurately."""
    # 1. Standard layout: card 0 = Codec, card 1 = USB, card 2 = HDMI
    devices_std = audio_driver.parse_aplay_l(APLAY_OUTPUT_STANDARD)
    assert len(devices_std) == 3

    assert devices_std[0]["card_num"] == 0
    assert devices_std[0]["card_id"] == "Codec"
    assert devices_std[0]["is_onboard_codec"] is True
    assert devices_std[0]["is_usb"] is False
    assert devices_std[0]["device_str"] == "plughw:0,0"

    assert devices_std[1]["card_num"] == 1
    assert devices_std[1]["card_id"] == "Device"
    assert devices_std[1]["is_onboard_codec"] is False
    assert devices_std[1]["is_usb"] is True
    assert devices_std[1]["device_str"] == "plughw:1,0"

    assert devices_std[2]["card_num"] == 2
    assert devices_std[2]["card_id"] == "sndhdmi"
    assert devices_std[2]["is_hdmi"] is True

    # 2. Reboot shifted layout: card 0 = USB, card 1 = audiocodec
    devices_shifted = audio_driver.parse_aplay_l(APLAY_OUTPUT_REBOOT_SHIFTED)
    assert len(devices_shifted) == 3

    assert devices_shifted[0]["card_num"] == 0
    assert devices_shifted[0]["is_usb"] is True
    assert devices_shifted[0]["device_str"] == "plughw:0,0"

    assert devices_shifted[1]["card_num"] == 1
    assert devices_shifted[1]["is_onboard_codec"] is True
    assert devices_shifted[1]["device_str"] == "plughw:1,0"


def test_detect_alsa_device_reboot_shift_handling():
    """Verify detect_alsa_device adapts to ALSA card index shifts across reboots."""
    # When preferred is onboard:
    # Before reboot (card 0 is Codec):
    dev_before = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_STANDARD, preferred="onboard")
    assert dev_before == "plughw:0,0"

    # After reboot (card 1 is audiocodec because USB card initialized first):
    dev_after = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_REBOOT_SHIFTED, preferred="onboard")
    assert dev_after == "plughw:1,0"

    # Armbian sun8i-codec (card 0):
    dev_armbian = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_ARMBIAN_SUN8I, preferred="onboard")
    assert dev_armbian == "plughw:0,0"


def test_detect_alsa_device_fallbacks():
    """Verify fallback hierarchy when primary device is missing."""
    # 1. Preferred onboard, but only USB audio exists -> Fallback to USB audio (plughw:0,0)
    dev_fallback_usb = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_ONLY_USB, preferred="onboard")
    assert dev_fallback_usb == "plughw:0,0"

    # 2. Preferred USB, but only onboard codec exists -> Fallback to onboard (plughw:0,0)
    dev_fallback_onboard = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_ONLY_ONBOARD, preferred="usb")
    assert dev_fallback_onboard == "plughw:0,0"

    # 3. Only HDMI exists -> Avoid HDMI output, fallback to 'default'
    dev_hdmi_fallback = audio_driver.detect_alsa_device(aplay_output=APLAY_OUTPUT_ONLY_HDMI, preferred="onboard")
    assert dev_hdmi_fallback == "default"

    # 4. No devices or empty output -> Fallback to 'default'
    assert audio_driver.detect_alsa_device(aplay_output="", preferred="onboard") == "default"


# =====================================================================
# 3. Non-blocking Auto-Retry on Busy Audio Device Tests
# =====================================================================

def test_audio_driver_non_blocking_play_wav(tmp_path):
    """Verify play_wav initiates playback non-blocking and returns in < 50ms without hanging the main loop."""
    test_wav = tmp_path / "quick_test.wav"
    _create_sample_wav(test_wav, duration=0.2)

    driver = audio_driver.AudioDriver()

    t_start = time.perf_counter()
    started = driver.play_wav(test_wav)
    t_elapsed = time.perf_counter() - t_start

    assert started is True
    # play_wav must return immediately so main loop/scheduler is never blocked
    assert t_elapsed < 0.05, f"play_wav took {t_elapsed:.4f}s, expected < 0.05s"

    driver.stop_audio()


def test_audio_driver_auto_retry_when_device_busy(tmp_path, monkeypatch):
    """Verify AudioDriver worker automatically retries when ALSA reports 'Device or resource busy',
    recovering cleanly without crashing or blocking the caller.
    """
    test_wav = tmp_path / "busy_test.wav"
    _create_sample_wav(test_wav, duration=0.5)

    monkeypatch.setattr(config, "SIMULATION", False)

    attempt_count = 0

    class MockBusyPopen:
        def __init__(self, cmd, stdout=None, stderr=None, text=False):
            nonlocal attempt_count
            attempt_count += 1
            self.cmd = cmd
            self._attempt = attempt_count
            # Attempts 1 and 2 fail with 'Device or resource busy'
            # Attempt 3 succeeds and plays audio
            self.returncode = 1 if self._attempt < 3 else 0

        def communicate(self, timeout=None):
            if self._attempt < 3:
                return ("", "aplay: main:831: audio open error: Device or resource busy")
            # Attempt 3: simulate active playing audio
            raise subprocess.TimeoutExpired(cmd=self.cmd, timeout=timeout)

        def poll(self):
            # Once communicating, attempt 3 finishes after a brief moment
            return 0 if self._attempt >= 3 else 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", MockBusyPopen)

    driver = audio_driver.AudioDriver()
    driver._alsa_device = "plughw:0,0"

    t_start = time.perf_counter()
    started = driver.play_wav(test_wav, max_retries=3, retry_delay_sec=0.05)
    t_call = time.perf_counter() - t_start

    # Caller must not be blocked by retries
    assert started is True
    assert t_call < 0.05

    # Wait briefly for background worker thread to execute retries
    time.sleep(0.35)

    # Verify background worker attempted retry
    assert attempt_count >= 3
    driver.stop_audio()


def test_audio_driver_emergency_stop_cancels_busy_retries(tmp_path, monkeypatch):
    """Verify stop_audio immediately halts retries and terminates worker thread."""
    test_wav = tmp_path / "perm_busy.wav"
    _create_sample_wav(test_wav, duration=1.0)

    monkeypatch.setattr(config, "SIMULATION", False)

    class MockForeverBusyPopen:
        def __init__(self, *args, **kwargs):
            self.returncode = 1

        def communicate(self, timeout=None):
            return ("", "Device or resource busy")

        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", MockForeverBusyPopen)

    driver = audio_driver.AudioDriver()
    driver._alsa_device = "plughw:0,0"

    started = driver.play_wav(test_wav, max_retries=10, retry_delay_sec=0.2)
    assert started is True

    # Call emergency stop immediately
    t_start = time.perf_counter()
    stopped = driver.stop_audio()
    t_stop = time.perf_counter() - t_start

    assert stopped is True
    assert t_stop < 0.1
    assert driver.is_playing() is False


# =====================================================================
# 4. HAL Facade & Audio Generation Consistency Tests
# =====================================================================

def test_hal_facade_re_exports():
    """Verify hal.py provides all unified hardware abstraction interfaces."""
    assert hasattr(hal, "AudioDriver")
    assert hasattr(hal, "detect_alsa_device")
    assert hasattr(hal, "parse_aplay_l")
    assert hasattr(hal, "atomic_replace_wav")
    assert hasattr(hal, "validate_wav_file")
    assert hasattr(hal, "generate_zero_pcm_wav")
    assert hasattr(hal, "is_standard_pcm_wav")
    assert hasattr(hal, "convert_to_standard_wav")
    assert hasattr(hal, "async_convert_to_standard_wav")
    assert hasattr(hal, "get_cached_silence_wav")
    assert hasattr(hal, "assemble_audio_sequence")
    assert hasattr(hal, "async_assemble_audio_sequence")
    assert hasattr(hal, "GPIORelayController")
    assert hasattr(hal, "rtc_time")


def test_audio_generation_consistency_constants_and_pipeline():
    """Verify consistency of audio pipeline constants and filter chains:
    - PremwadeeNeural (female): rate +8%, pitch +2Hz
    - NiwatNeural (male): rate +5%, pitch +5Hz
    - Intro chime 3.0s, outro chime ~3.0s, trailing silence 1.00s, inter-round pause 1.50s
    - Broadcast EQ and loudnorm filter
    """
    # 1. Voice mapping and calibration
    assert tts_thai.VOICE_MAP["female"] == "th-TH-PremwadeeNeural"
    assert tts_thai.VOICE_MAP["male"] == "th-TH-NiwatNeural"

    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-PremwadeeNeural"]["rate"] == "+8%"
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-PremwadeeNeural"]["pitch"] in ("+0Hz", "+2Hz")
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-NiwatNeural"]["rate"] == "+5%"
    assert tts_thai.VOICE_OPTIMAL_CALIBRATION["th-TH-NiwatNeural"]["pitch"] in ("+0Hz", "+5Hz")

    # 2. Timing constants
    assert tts_thai.CHIME_INTRO_DURATION_SEC == 3.00
    assert tts_thai.INTER_ROUND_PAUSE_SEC == 1.50
    assert tts_thai.TRAILING_SILENCE_SEC == 1.00

    # 3. Broadcast EQ & Loudnorm filter specifications
    eq = tts_thai.BROADCAST_VOICE_EQ_FILTER
    assert "highpass=f=85" in eq
    assert "f=2800" in eq and ("gain=2" in eq or "g=2" in eq)
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in tts_thai.LOUDNORM_FILTER or "loudnorm=I=-16:TP=-1.5:LRA=11" in eq


def test_silence_wav_cache_reuse(tmp_path):
    """Verify get_cached_silence_wav reuses the existing file without redundant eMMC writes."""
    s1 = tts_thai.get_cached_silence_wav(0.25)
    assert s1.exists()
    assert s1.stat().st_size > 44

    mtime1 = s1.stat().st_mtime
    s2 = tts_thai.get_cached_silence_wav(0.25)
    assert s1 == s2
    assert s2.stat().st_mtime == mtime1

    with wave.open(str(s1), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 44100
        dur = wf.getnframes() / 44100.0
        assert abs(dur - 0.25) < 0.01


def test_assemble_audio_sequence_and_async(tmp_path):
    """Verify assemble_audio_sequence and async_assemble_audio_sequence concatenate cleanly."""
    import asyncio
    f1 = tmp_path / "part1.wav"
    f2 = tmp_path / "part2.wav"
    tts_thai.generate_silence_wav(f1, duration=0.20)
    tts_thai.generate_silence_wav(f2, duration=0.30)

    out_sync = tmp_path / "out_sync.wav"
    ok = tts_thai.assemble_audio_sequence([f1, f2], out_sync, use_loudnorm=False, channels=1)
    assert ok is True
    assert out_sync.exists()

    with wave.open(str(out_sync), "rb") as wf:
        dur = wf.getnframes() / float(wf.getframerate())
        assert abs(dur - 0.50) < 0.05

    out_async = tmp_path / "out_async.wav"
    ok_async = asyncio.run(tts_thai.async_assemble_audio_sequence([f1, f2], out_async, use_loudnorm=False, channels=1))
    assert ok_async is True
    assert out_async.exists()


def test_fast_path_standard_wav_bypass(tmp_path):
    """Verify is_standard_pcm_wav and Fast-Path bypass redundant FFmpeg conversion."""
    from app.audio.audio_driver import is_standard_pcm_wav, convert_to_standard_wav
    std_wav = tmp_path / "std_audio.wav"
    # Create 44.1kHz 16-bit Stereo WAV
    n_frames = int(44100 * 0.5)
    with wave.open(str(std_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x00\x00\x00\x00" * n_frames)

    assert is_standard_pcm_wav(std_wav, target_channels=2, target_rate=44100, target_width=2) is True

    out_wav = tmp_path / "copied_std.wav"
    dur = convert_to_standard_wav(std_wav, out_wav)
    assert abs(dur - 0.5) < 0.05
    assert out_wav.exists()
    assert is_standard_pcm_wav(out_wav, target_channels=2, target_rate=44100, target_width=2) is True

