"""Orange Pi PC Plus Thai Text-To-Speech (TTS) & Audio Mastering Pipeline.

Features:
1. Thai Text Pre-processing:
   - Automatic conversion of time formats (e.g. '08:30 น.' -> 'แปดนาฬิกา สามสิบนาที', '12:00 น.' -> 'สิบสองนาฬิกา')
   - Full Thai integer conversion (e.g. 5 -> ห้า, 25 -> ยี่สิบห้า)
   - Segment parsing for natural breathing pause injection:
     * [PAUSE:1.0] -> 1.00s silence
     * [PAUSE:0.5] -> 0.50s silence
     * Double space / newline -> 0.70s silence
     * Single space -> 0.35s silence
2. Dual-Engine Hybrid TTS:
   - Primary: Microsoft Edge-TTS (th-TH-PremwadeeNeural / th-TH-NiwatNeural)
   - Offline Fallback: Piper ONNX -> Windows SAPI / espeak-ng -> Built-in Emergency Synthesizer
3. Audio Mastering with FFmpeg:
   - 2-tone melodic chime (chime_intro.wav, 2.0s) + 0.8s silence + speech (+ repeats)
   - EBU R128 Loudness Normalization (loudnorm=I=-16:TP=-1.5:LRA=11)
   - Export: PCM 16-bit, 44.1kHz, stereo (-ar 44100 -ac 2 -c:a pcm_s16le)
4. Pre-Flight Audio Validation (Layer 1 Safeguard):
   - File size > 10KB (10,240 bytes), Duration > 0.5s, SHA-256 hash computation.
"""

import asyncio
from datetime import datetime
import hashlib
import logging
import math
import os
from pathlib import Path
import re
import time
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from typing import Any
import uuid
import wave

from app.core import config

logger = logging.getLogger("OrangePiPA.TTS")

_REAL_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_REAL_SHA256_LOCK = threading.Lock()


def _get_real_file_sha256(path: Path, st: os.stat_result | None = None) -> str:
    """Return real file content SHA-256 with RAM memoization keyed by (resolved_path, size, mtime_ns)."""
    stat_res = st or path.stat()
    key = (str(path.resolve()), int(stat_res.st_size), int(stat_res.st_mtime_ns))
    with _REAL_SHA256_LOCK:
        hit = _REAL_SHA256_CACHE.get(key)
        if hit is not None:
            return hit
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _REAL_SHA256_LOCK:
        if len(_REAL_SHA256_CACHE) > 256:
            _REAL_SHA256_CACHE.clear()
        _REAL_SHA256_CACHE[key] = digest
    return digest

THAI_DIGITS = ["ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
THAI_UNITS = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน", "ล้าน"]

VOICE_MAP = {
    "female": "th-TH-PremwadeeNeural",
    "male": "th-TH-NiwatNeural",
}

VOICE_OPTIMAL_CALIBRATION: dict[str, dict[str, str]] = {
    "th-TH-PremwadeeNeural": {"rate": "+8%", "pitch": "+2Hz"},
    "th-TH-NiwatNeural": {"rate": "+5%", "pitch": "+5Hz"},
    "female": {"rate": "+8%", "pitch": "+2Hz"},
    "male": {"rate": "+5%", "pitch": "+5Hz"},
}

VOICE_PITCH_MAP: dict[str, str] = {
    "th-TH-PremwadeeNeural": "+2Hz",
    "th-TH-NiwatNeural": "+5Hz",
    "female": "+2Hz",
    "male": "+5Hz",
}

BROADCAST_VOICE_EQ_FILTER = "highpass=f=85,equalizer=f=220:t=q:w=1.2:g=1.5,equalizer=f=2800:t=q:w=1.2:g=2,acompressor=threshold=-18dB:ratio=2.5:attack=15:release=150,loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=-1.5dB:attack=5:release=50"
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=-1.5dB:attack=5:release=50"
_EDGE_VOICE_COOLDOWN: dict[str, float] = {}
_EDGE_FAILURES: dict[str, int] = {}


def _rest_voice(voice_name: str) -> None:
    """While the service is down, go to the stand-in voice at once: 2, 10, then 30 minutes without trying again."""
    failures = _EDGE_FAILURES[voice_name] = _EDGE_FAILURES.get(voice_name, 0) + 1
    _EDGE_VOICE_COOLDOWN[voice_name] = time.time() + (120.0, 600.0, 1800.0)[min(failures, 3) - 1]
_EDGE_SYNTH_LOCK = threading.Lock()

_has_loudnorm: bool | None = None

def has_loudnorm_filter() -> bool:
    """Check if loudnorm filter is supported by installed ffmpeg binary."""
    global _has_loudnorm
    if _has_loudnorm is None:
        try:
            res = subprocess.run(["ffmpeg", "-filters"], capture_output=True, text=True, check=False, timeout=15)
            _has_loudnorm = "loudnorm" in (res.stdout or "")
        except Exception:
            _has_loudnorm = False
    return _has_loudnorm

CUSTOM_PRONUNCIATIONS: dict[str, str] = {
    "ปวช.": "ปอ วอ ชอ",
    "ปวส.": "ปอ วอ สอ",
    "อศจ.": "ออ สอ จอ",
    "สอศ.": "สอ ออ สอ",
    "PTC": "พี ที ซี",
    "SmartVoice": "สมาร์ทวอยซ์",
}

def get_voice_pitch(voice_name: str, custom_pitch: str | None = None) -> str:
    """Return tuned cheerful pitch for specified voice (+0Hz default for Azure TTS compatibility)."""
    if custom_pitch:
        return custom_pitch
    if "Premwadee" in voice_name or str(voice_name).lower() in ("female", "woman", "หญิง"):
        return VOICE_PITCH_MAP.get(voice_name, "+0Hz")
    if "Niwat" in voice_name or str(voice_name).lower() in ("male", "man", "ชาย"):
        return VOICE_PITCH_MAP.get(voice_name, "+0Hz")
    return VOICE_PITCH_MAP.get(voice_name, "+0Hz")

def resolve_voice_rate(voice_name: str, speed: Any = 1.0) -> str:
    """Resolve Edge-TTS speech rate string based on per-voice optimal calibration:
    - Default speed (1.0, 1.00x, 'auto', None):
        * Female (PremwadeeNeural): '+8%'
        * Male (NiwatNeural): '+5%'
    - Custom speeds adjust deterministically relative to optimal baseline.
    """
    is_male = "Niwat" in voice_name or str(voice_name).lower() in ("male", "man", "ชาย")
    base_cal = VOICE_OPTIMAL_CALIBRATION["th-TH-NiwatNeural"] if is_male else VOICE_OPTIMAL_CALIBRATION["th-TH-PremwadeeNeural"]

    if speed is None:
        return base_cal["rate"]

    speed_str = str(speed).strip().lower()
    if speed_str in ("1.0", "1.00", "1.0x", "1.00x", "1x", "1", "auto", "default", "standard"):
        return base_cal["rate"]

    try:
        val = float(speed_str.rstrip("x"))
        if abs(val - 1.0) < 0.05:
            return base_cal["rate"]
        base_pct = 5 if is_male else 8
        relative_pct = int(round((val - 1.0) * 100))
        final_pct = base_pct + relative_pct
        return f"{final_pct:+d}%"
    except Exception:
        return base_cal["rate"]

def adjust_polite_particle(text: str, voice: str) -> str:
    """Adjust polite sentence-ending particles to match the speaker's gender:
    - Female (Premwadee): converts 'ครับ' -> 'ค่ะ', 'นะครับ' -> 'นะคะ'
    - Male (Niwat): converts 'ค่ะ' / 'คะ' -> 'ครับ', 'นะคะ' / 'นะค่ะ' / 'น่ะค่ะ' -> 'นะครับ'
    Only matches at sentence endings, before spaces, newlines, or punctuation.
    """
    is_male = "Niwat" in voice or str(voice).lower() in ("male", "man", "ชาย")
    boundary = r"(?=[ \t\n\r,\.!\?]|$)"

    if not is_male:
        text = re.sub(rf"นะครับ{boundary}", "นะคะ", text)
        text = re.sub(rf"ครับ{boundary}", "ค่ะ", text)
    else:
        text = re.sub(rf"(?:นะคะ|นะค่ะ|น่ะค่ะ){boundary}", "นะครับ", text)
        text = re.sub(rf"(?:ค่ะ|คะ){boundary}", "ครับ", text)

    return text

def apply_custom_pronunciations(text: str) -> str:
    """Replace institutional acronyms and specific terms with phonetic Thai pronunciations."""
    processed = text
    for phrase, spoken in sorted(CUSTOM_PRONUNCIATIONS.items(), key=lambda x: len(x[0]), reverse=True):
        if re.search(r"^[A-Za-z]+$", phrase):
            pattern = rf"\b{re.escape(phrase)}\b"
            processed = re.sub(pattern, spoken, processed, flags=re.IGNORECASE)
        else:
            processed = re.sub(rf"{re.escape(phrase)}(?=\d)", f"{spoken} ", processed)
            processed = processed.replace(phrase, spoken)
    return processed

SPEED_MAP = {
    "0.85x": "-15%",
    "0.92x": "-8%",
    "1.00x": "+0%",
    "1.20x": "+20%",
}

def num_to_thai(number: int) -> str:
    """Convert integer to natural Thai spoken words."""
    if number == 0:
        return THAI_DIGITS[0]

    if number < 0:
        return "ลบ" + num_to_thai(abs(number))

    text = ""
    millions = number // 1_000_000
    remainder = number % 1_000_000

    if millions > 0:
        text += num_to_thai(millions) + "ล้าน"

    if remainder == 0 and millions > 0:
        return text

    digits = [int(d) for d in str(remainder)]
    n_digits = len(digits)

    for i, d in enumerate(digits):
        pos = n_digits - i - 1
        if d == 0:
            continue

        if pos == 0:
            if d == 1 and n_digits > 1:
                text += "เอ็ด"
            else:
                text += THAI_DIGITS[d]
        elif pos == 1:
            if d == 1:
                text += "สิบ"
            elif d == 2:
                text += "ยี่สิบ"
            else:
                text += THAI_DIGITS[d] + "สิบ"
        else:
            text += THAI_DIGITS[d] + THAI_UNITS[pos]

    return text

def _convert_time_match(match: re.Match[str]) -> str:
    """Convert regex time match (HH:MM) to spoken Thai without adding extra spaces."""
    hour = int(match.group(1))
    minute = int(match.group(2))

    hour_thai = num_to_thai(hour)
    if minute == 0:
        return f"{hour_thai}นาฬิกา"
    minute_thai = num_to_thai(minute)
    return f"{hour_thai}นาฬิกา{minute_thai}นาที"

def preprocess_thai_text(text: str) -> str:
    """Preprocess Thai text: expands time strings, custom acronyms, and digits into spoken Thai words.
    Preserves explicit [PAUSE:X] markers intact while clamping durations safely.
    """
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or "")).strip()
    pause_placeholders: list[tuple[str, str]] = []

    def _stash_pause(m: re.Match[str]) -> str:
        token = f"__PTCPAUSE{len(pause_placeholders)}__"
        pause_placeholders.append((token, m.group(0)))
        return token

    cleaned = re.sub(r"\[PAUSE:[0-9.]+\]", _stash_pause, cleaned)

    time_pattern = r"(?<!\d)([0-2]?[0-9])[:.]([0-5][0-9])(?:\s*(?:น\.|น|นาฬิกา))?(?!\d)"

    def _replace_time_with_breath_pause(m: re.Match[str]) -> str:
        spoken_time = _convert_time_match(m).strip()
        rest = cleaned[m.end():].lstrip(" \t")
        if rest and not rest.startswith(("\n", ",", "，", "。", ".")):
            return f"{spoken_time}, "
        return spoken_time

    cleaned = re.sub(time_pattern, _replace_time_with_breath_pause, cleaned)

    cleaned = apply_custom_pronunciations(cleaned)

    def _replace_number(m: re.Match[str]) -> str:
        return num_to_thai(int(m.group(0))).strip()

    cleaned = re.sub(r"(?<![a-zA-Z0-9_])\d+(?![a-zA-Z0-9_])", _replace_number, cleaned)

    cleaned = re.sub(r"([เแโใไ\u0E40-\u0E44])\s+([\u0E00-\u0E7F])", r"\1\2", cleaned)

    cleaned = re.sub(r"([^\d\s])\1{2,}", r"\1\1", cleaned)

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.split("\n")]
    cleaned = "\n".join(lines)

    for token, original in pause_placeholders:
        cleaned = cleaned.replace(token, original)

    return cleaned.strip()

def validate_wav_file(path: Path | str, min_size: int = 44) -> bool:
    """Validate WAV file integrity: size >= min_size, valid RIFF/WAVE header, and readable wave stream.

    A minimal valid RIFF WAV header requires at least 44 bytes.
    """
    p = Path(path)
    if not p.exists() or p.stat().st_size < min_size:
        return False
    try:
        with open(p, "rb") as f:
            header = f.read(12)
            if len(header) < 12:
                return False
            if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return False
        with wave.open(str(p), "rb") as wf:
            if wf.getnchannels() < 1 or wf.getframerate() <= 0 or wf.getsampwidth() < 1:
                return False
        return True
    except Exception as e:
        logger.warning(f"WAV validation check failed for {p}: {e}")
        return False

def atomic_replace_wav(temp_path: Path | str, target_path: Path | str, min_size: int = 44) -> bool:
    """Validate temporary WAV file integrity and atomically commit to target_path via os.replace.

    Guarantees that power loss never corrupts cache files (write to .tmp first,
    validate header and size > 44 bytes, then atomic rename/replace).
    """
    tmp = Path(temp_path)
    tgt = Path(target_path)
    if not validate_wav_file(tmp, min_size=min_size):
        logger.error(f"Cannot commit invalid WAV file {tmp} to {tgt} (integrity check failed)")
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return False

    tgt.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, tgt)
    return True

def ensure_chime_file(output_path: Path | str | None = None) -> Path:
    """Load or generate a high-quality chime intro WAV file (~3.0s duration).

    Priority:
      1. static/chime_intro.wav (mastered from project custom chime, ~3.0s).
      2. Existing target if valid (> 10KB).
      3. Emergency Fallback: Synthetic 2-tone melodic chime intro (3.0s).
    """
    target = Path(output_path) if output_path else (config.AUDIO_CACHE_DIR / "chime_intro.wav")
    static_chime = config.BASE_DIR / "static" / "chime_intro.wav"

    if static_chime.exists() and static_chime.stat().st_size > 10000:
        if target.resolve() != static_chime.resolve():
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.stat().st_mtime < static_chime.stat().st_mtime or not validate_wav_file(target, min_size=10000):
                tmp_copy = target.parent / f"{target.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
                cmd_conv = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-i", str(static_chime.resolve()),
                    "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                    str(tmp_copy.resolve()),
                ]
                res_c = subprocess.run(cmd_conv, capture_output=True, text=True, check=False, timeout=30)
                if res_c.returncode == 0 and tmp_copy.exists():
                    atomic_replace_wav(tmp_copy, target, min_size=44)
                else:
                    shutil.copy2(static_chime, tmp_copy)
                    atomic_replace_wav(tmp_copy, target, min_size=44)
        return target

    if target.exists() and target.stat().st_size > 10000 and validate_wav_file(target):
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.parent / f"{target.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
    sample_rate = 44100
    duration = 3.0
    dur_clamped = max(0.05, min(10.0, float(duration)))
    num_samples = int(sample_rate * dur_clamped)

    f1 = 587.33  # D5
    f2 = 880.00  # A5

    frames = bytearray()
    for i in range(num_samples):
        t = i / sample_rate
        if t < 1.3:
            amp = math.exp(-2.2 * t)
            val = amp * math.sin(2 * math.pi * f1 * t)
        else:
            t2 = t - 1.3
            amp = math.exp(-2.0 * t2)
            val = amp * math.sin(2 * math.pi * f2 * t2)

        int_val = int(val * 24000)
        int_val = max(-32767, min(32767, int_val))
        frames.extend(struct.pack("<h", int_val))

    with wave.open(str(tmp_target), "wb") as wf:
        wf.setnchannels(1)      # Mono
        wf.setsampwidth(2)      # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(frames)

    atomic_replace_wav(tmp_target, target, min_size=44)
    logger.info(f"Generated fallback synthetic chime intro: {target}")
    return target

CHIME_INTRO_DURATION_SEC = 3.00
POST_CHIME_PAUSE_SEC = 0.25
INTER_ROUND_PAUSE_SEC = 1.50
PRE_OUTRO_PAUSE_SEC = 0.60
CHIME_OUTRO_DURATION_SEC = 1.50
TRAILING_SILENCE_SEC = 1.00

def ensure_outro_chime_file(output_path: Path | str | None = None, force_regenerate: bool = False) -> Path:
    """Load or generate a high-quality closing chime (outro) WAV file (~3.0s duration).

    Priority:
      1. Check for custom_outro.* (e.g., .mp3, .wav, .m4a, .ogg) in BASE_DIR -> convert to WAV.
      2. If missing, reverse static/chime_intro.wav via FFmpeg areverse, trim leading silence,
         apply soft fade in (0.05s) and smooth fade out (0.30s).
      3. Existing static/chime_outro.wav or target (> 5KB, ~3.0s).
      4. Emergency Fallback: Synthetic melodic outro chime (~3.0s).
    """
    target = Path(output_path) if output_path else (config.AUDIO_CACHE_DIR / "chime_outro.wav")
    static_outro = config.BASE_DIR / "static" / "chime_outro.wav"
    static_intro = config.BASE_DIR / "static" / "chime_intro.wav"

    def _sync_outro(src: Path):
        for dest in (target,):
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.resolve() != src.resolve() and (not dest.exists() or not validate_wav_file(dest)):
                    tmp_c = dest.parent / f"{dest.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
                    shutil.copy2(src, tmp_c)
                    atomic_replace_wav(tmp_c, dest, min_size=44)
            except Exception:
                pass

    custom_candidates = list((config.BASE_DIR / "assets" / "audio").glob("custom_outro.*")) + list(config.BASE_DIR.glob("custom_outro.*")) + list(Path(".").glob("custom_outro.*"))
    for cand in custom_candidates:
        if cand.is_file() and cand.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"):
            try:
                static_outro.parent.mkdir(parents=True, exist_ok=True)
                if (
                    not force_regenerate
                    and static_outro.is_file()
                    and validate_wav_file(static_outro, min_size=5000)
                    and static_outro.stat().st_mtime >= cand.stat().st_mtime
                ):
                    _sync_outro(static_outro)
                    return target
                dur = 3.60
                try:
                    with wave.open(str(cand), "rb") as wf:
                        dur = wf.getnframes() / float(wf.getframerate())
                except Exception:
                    pass
                fade_start = max(0.0, dur - 0.30)
                tmp_outro = static_outro.parent / f"{static_outro.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
                cmd = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-i", str(cand.resolve()),
                    "-af", f"afade=t=in:st=0:d=0.05,afade=t=out:st={fade_start:.3f}:d=0.30",
                    "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                    str(tmp_outro.resolve()),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
                if res.returncode == 0 and tmp_outro.exists() and tmp_outro.stat().st_size > 5000:
                    if atomic_replace_wav(tmp_outro, static_outro, min_size=5000):
                        logger.info(f"Converted custom outro chime from {cand.name} to {static_outro.name}")
                        _sync_outro(static_outro)
                        return target
                elif tmp_outro.exists():
                    tmp_outro.unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"Error converting custom outro {cand.name}: {e}")

    should_regenerate = force_regenerate or not static_outro.exists() or static_outro.stat().st_size < 5000
    if not should_regenerate and static_outro.exists():
        try:
            with wave.open(str(static_outro), "rb") as wf:
                old_dur = wf.getnframes() / float(wf.getframerate())
                if old_dur < 2.5:
                    should_regenerate = True
        except Exception:
            should_regenerate = True

    if static_intro.exists() and static_intro.stat().st_size > 5000 and should_regenerate:
        try:
            static_outro.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_f:
                tmp_rev = Path(tmp_f.name)
            try:
                cmd_rev = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-i", str(static_intro.resolve()),
                    "-af", "areverse,silenceremove=start_periods=1:start_duration=0.01:start_threshold=-45dB,afade=t=in:st=0:d=0.05",
                    "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                    str(tmp_rev.resolve()),
                ]
                res_rev = subprocess.run(cmd_rev, capture_output=True, text=True, check=False, timeout=60)
                if res_rev.returncode == 0 and tmp_rev.exists() and tmp_rev.stat().st_size > 5000:
                    dur = 3.0
                    try:
                        with wave.open(str(tmp_rev), "rb") as wf:
                            dur = wf.getnframes() / float(wf.getframerate())
                    except Exception:
                        pass
                    fade_start = max(0.0, dur - 0.30)
                    cmd_fade = [
                        "ffmpeg", "-y", "-loglevel", "error",
                        "-i", str(tmp_rev.resolve()),
                        "-af", f"afade=t=out:st={fade_start:.3f}:d=0.30",
                        "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                        str(static_outro.resolve()),
                    ]
                    res_fade = subprocess.run(cmd_fade, capture_output=True, text=True, check=False, timeout=60)
                    if res_fade.returncode == 0 and static_outro.exists() and static_outro.stat().st_size > 5000:
                        logger.info(f"Generated reversed closing chime outro ({dur:.2f}s) from {static_intro.name}")
                        _sync_outro(static_outro)
                        return target
            finally:
                if tmp_rev.exists():
                    tmp_rev.unlink(missing_ok=True)
        except Exception as e:
            logger.warning(f"Error creating reversed outro chime from {static_intro.name}: {e}")

    if static_outro.exists() and static_outro.stat().st_size > 5000:
        _sync_outro(static_outro)
        return target

    if target.exists() and target.stat().st_size > 5000:
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.parent / f"{target.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
    sample_rate = 44100
    duration = 3.00
    dur_clamped = max(0.05, min(10.0, float(duration)))
    num_samples = int(sample_rate * dur_clamped)

    f1 = 783.99  # G5
    f2 = 523.25  # C5

    frames = bytearray()
    split_t = 1.30
    for i in range(num_samples):
        t = i / sample_rate
        if t < split_t:
            amp = math.exp(-2.2 * t)
            val = amp * (0.82 * math.sin(2 * math.pi * f1 * t) + 0.18 * math.sin(4 * math.pi * f1 * t))
        else:
            t2 = t - split_t
            amp = math.exp(-2.0 * t2)
            val = amp * (0.82 * math.sin(2 * math.pi * f2 * t2) + 0.18 * math.sin(4 * math.pi * f2 * t2))

        if t < 0.05:
            val *= (t / 0.05)
        elif t > (duration - 0.30):
            val *= max(0.0, (duration - t) / 0.30)

        int_val = int(val * 24000)
        int_val = max(-32767, min(32767, int_val))
        frames.extend(struct.pack("<h", int_val))

    with wave.open(str(tmp_target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)

    atomic_replace_wav(tmp_target, target, min_size=44)

    if not static_outro.exists():
        try:
            static_outro.parent.mkdir(parents=True, exist_ok=True)
            tmp_static = static_outro.parent / f"{static_outro.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
            shutil.copy2(target, tmp_static)
            atomic_replace_wav(tmp_static, static_outro, min_size=44)
        except Exception:
            pass

    _sync_outro(target)
    logger.info(f"Generated synthetic closing chime outro: {target}")
    return target

def generate_silence_wav(output_path: Path | str, duration: float, sample_rate: int = 44100) -> Path:
    """Create a silent WAV file of specified duration via atomic file write."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.parent / f"{target.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
    dur_clamped = max(0.05, min(10.0, float(duration)))
    num_samples = int(sample_rate * dur_clamped)
    data = b"\x00\x00" * num_samples
    with wave.open(str(tmp_target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(data)
    atomic_replace_wav(tmp_target, target, min_size=44)
    return target

_silence_cache: dict[tuple[float, int], Path] = {}

def get_cached_silence_wav(duration: float, sample_rate: int = 44100) -> Path:
    """Return a cached silent WAV file of specified duration.

    Reuses existing silence WAV files to eliminate repeated flash memory wear on Orange Pi eMMC.
    Persists in config.AUDIO_CACHE_DIR / "silence".
    """
    dur_rounded = round(max(0.05, min(10.0, float(duration))), 3)
    key = (dur_rounded, sample_rate)
    if key in _silence_cache and _silence_cache[key].exists() and validate_wav_file(_silence_cache[key], min_size=44):
        return _silence_cache[key]

    silence_dir = config.AUDIO_CACHE_DIR / "silence"
    silence_dir.mkdir(parents=True, exist_ok=True)
    filename = f"silence_{dur_rounded:.3f}s_{sample_rate}hz.wav"
    target = silence_dir / filename

    expected_samples = int(sample_rate * dur_rounded)
    expected_size = expected_samples * 2 + 44  # 16-bit mono PCM

    if target.exists() and abs(target.stat().st_size - expected_size) <= 4:
        if validate_wav_file(target, min_size=44):
            _silence_cache[key] = target
            return target

    generate_silence_wav(target, duration=dur_rounded, sample_rate=sample_rate)
    _silence_cache[key] = target
    return target

def get_master_volume_percent() -> int:
    try:
        from app.db import database
        settings = database.get_app_settings()
        return max(0, min(100, int(settings.get("master_volume", 80))))
    except Exception:
        return 80


def assemble_audio_sequence(
    inputs: list[Path | str],
    output_path: Path | str,
    use_loudnorm: bool = True,
    channels: int = 1,
    volume_percent: int | None = None,
) -> bool:
    """Consolidate audio sequence into output_path using FFmpeg concat filter and atomic commit.

    Fast-Path: If inputs has only 1 file and it already matches standard PCM format (44.1kHz 16-bit mono),
    directly copy via atomic_replace_wav without invoking FFmpeg.
    """
    outp = Path(output_path)
    outp.parent.mkdir(parents=True, exist_ok=True)
    vol_pct = max(0, min(100, int(volume_percent))) if volume_percent is not None else get_master_volume_percent()
    vol_scale = vol_pct / 100.0

    valid_inputs = [Path(p) for p in inputs if Path(p).exists() and Path(p).stat().st_size > 44]
    if not valid_inputs:
        logger.error("assemble_audio_sequence: No valid inputs provided")
        return False

    if len(valid_inputs) == 1 and vol_pct == 100:
        single_in = valid_inputs[0]
        try:
            with wave.open(str(single_in), "rb") as wf:
                if (
                    wf.getnchannels() == channels
                    and wf.getsampwidth() == 2
                    and wf.getframerate() == 44100
                    and not use_loudnorm
                ):
                    tmp_copy = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
                    shutil.copy2(single_in, tmp_copy)
                    return atomic_replace_wav(tmp_copy, outp, min_size=44)
        except Exception:
            pass

    tmp_master_out = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
    if len(valid_inputs) > 12:
        list_file = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.concat.txt"
        try:
            with open(list_file, "w", encoding="utf-8") as lf:
                for inp in valid_inputs:
                    escaped = str(inp.resolve()).replace("'", "'\\''")
                    lf.write(f"file '{escaped}'\n")
            af_chain = (
                f"loudnorm=I=-16:TP=-1.5:LRA=11,volume={vol_scale:.2f},alimiter=limit=-1.0dB:attack=5:release=50"
                if (use_loudnorm and has_loudnorm_filter())
                else (f"volume={1.2 * vol_scale:.2f},alimiter=limit=-1.0dB:attack=5:release=50" if vol_pct != 100 else None)
            )
            cmd_demux = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file.resolve())]
            if af_chain:
                cmd_demux.extend(["-af", af_chain])
            cmd_demux.extend(["-ar", "44100", "-ac", str(channels), "-c:a", "pcm_s16le", "-f", "wav", str(tmp_master_out.resolve())])
            res_d = subprocess.run(cmd_demux, capture_output=True, text=True, check=False, timeout=180)
            if res_d.returncode == 0 and tmp_master_out.exists() and tmp_master_out.stat().st_size > 44:
                return atomic_replace_wav(tmp_master_out, outp, min_size=44)
        finally:
            list_file.unlink(missing_ok=True)

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for inp in valid_inputs:
        cmd.extend(["-i", str(inp.resolve())])

    n_inputs = len(valid_inputs)
    filter_complex = "".join(f"[{i}:a]" for i in range(n_inputs))
    filter_complex += f"concat=n={n_inputs}:v=0:a=1[a_concat];"
    if use_loudnorm and has_loudnorm_filter():
        filter_complex += f"[a_concat]loudnorm=I=-16:TP=-1.5:LRA=11,volume={vol_scale:.2f},alimiter=limit=-1.0dB:attack=5:release=50[a_out]"
    else:
        filter_complex += f"[a_concat]volume={1.2 * vol_scale:.2f},alimiter=limit=-1.0dB:attack=5:release=50[a_out]"

    cmd.extend([
        "-filter_complex", filter_complex,
        "-map", "[a_out]",
        "-ar", "44100",
        "-ac", str(channels),
        "-c:a", "pcm_s16le",
        "-f", "wav",
        str(tmp_master_out.resolve()),
    ])

    res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
    if res.returncode != 0:
        logger.warning(f"FFmpeg mastering with loudnorm failed ({res.stderr.strip()}), falling back to simple concat...")
        try:
            filter_fallback = "".join(f"[{i}:a]" for i in range(n_inputs)) + f"concat=n={n_inputs}:v=0:a=1[a_out]"
            cmd_fallback = ["ffmpeg", "-y", "-loglevel", "error"]
            for inp in valid_inputs:
                cmd_fallback.extend(["-i", str(inp.resolve())])
            cmd_fallback.extend([
                "-filter_complex", filter_fallback,
                "-map", "[a_out]",
                "-ar", "44100",
                "-ac", str(channels),
                "-c:a", "pcm_s16le",
                "-f", "wav",
                str(tmp_master_out.resolve()),
            ])
            res_fb = subprocess.run(cmd_fallback, capture_output=True, text=True, check=False, timeout=180)
            if res_fb.returncode != 0 or not tmp_master_out.exists():
                logger.error(f"FFmpeg fallback mastering error: {res_fb.stderr}")
                shutil.copy2(valid_inputs[0], tmp_master_out)
        except Exception as e_fb:
            logger.error(f"FFmpeg fallback exception: {e_fb}")
            shutil.copy2(valid_inputs[0], tmp_master_out)

    return atomic_replace_wav(tmp_master_out, outp, min_size=44)

async def async_assemble_audio_sequence(
    inputs: list[Path | str],
    output_path: Path | str,
    use_loudnorm: bool = True,
    channels: int = 1,
) -> bool:
    """Non-blocking async version of assemble_audio_sequence for unified pipeline."""
    return await asyncio.to_thread(assemble_audio_sequence, inputs, output_path, use_loudnorm, channels)

def parse_speech_segments(text: str) -> list[tuple[str, Any]]:
    """Parse text into speech and pause segments based on natural Thai broadcast cadence:
    - Normal spaces / multiple spaces: Kept together within the text chunk so Edge-TTS generates continuous natural prosody.
    - Newline ('\n+'): 0.25s natural sentence/breath pause between paragraphs.
    - Explicit tags [PAUSE:X]: silence of X seconds (backward compatibility).
    - Text chunks are stripped of leading/trailing spaces.
    """
    clean_text = text.strip()
    pattern = r"(\[PAUSE:[0-9.]+\]|\n+)"
    raw_tokens = re.split(pattern, clean_text)
    segments: list[tuple[str, Any]] = []

    for token in raw_tokens:
        if not token:
            continue
        if token.startswith("[PAUSE:") and token.endswith("]"):
            try:
                dur = max(0.05, min(10.0, float(token[7:-1])))
                segments.append(("pause", dur))
            except ValueError:
                pass
        elif "\n" in token:
            segments.append(("pause", 0.25))
        else:
            chunk = token.strip()
            if re.search(r"[\w\u0E00-\u0E7F]", chunk):
                segments.append(("text", chunk))

    while segments and segments[0][0] == "pause":
        segments.pop(0)
    while segments and segments[-1][0] == "pause":
        segments.pop()

    return segments


def _split_long_text(text: str, max_chars: int = 450) -> list[str]:
    """Split a long single-paragraph text into chunks of at most max_chars at natural boundaries."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or "")).strip()
    if len(cleaned) <= max_chars:
        return [cleaned] if cleaned else []

    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        cut = -1
        for sep in ("\n", " ", ",", "，", "。", ")", "ๆ"):
            idx = window.rfind(sep)
            if idx >= max_chars // 2:
                cut = idx + (0 if sep in ("\n", " ") else 1)
                break
        if cut <= 0:
            cut = max_chars
        part = remaining[:cut].strip()
        if part:
            chunks.append(part)
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def prepare_tts_chunks(text: str, max_chars: int = 450) -> list[tuple[str, Any]]:
    """Prepare long or multi-line text for reliable TTS synthesis:
    - Merges consecutive short newline-separated lines (0.25s implicit pause) up to max_chars
      using ', ' so Edge-TTS/gTTS keep natural cadence with far fewer API requests.
    - Preserves explicit [PAUSE:X] tags.
    - Splits any paragraph longer than max_chars at natural boundaries.
    """
    raw_segments = parse_speech_segments(text)
    if not raw_segments:
        return []

    merged: list[tuple[str, Any]] = []
    i = 0
    while i < len(raw_segments):
        kind, val = raw_segments[i]
        if kind == "text":
            buf = str(val).strip()
            while (
                i + 2 < len(raw_segments)
                and raw_segments[i + 1] == ("pause", 0.25)
                and raw_segments[i + 2][0] == "text"
            ):
                nxt = str(raw_segments[i + 2][1]).strip()
                if len(buf) + 2 + len(nxt) <= max_chars:
                    buf = f"{buf}, {nxt}"
                    i += 2
                else:
                    break
            for sub in _split_long_text(buf, max_chars=max_chars):
                merged.append(("text", sub))
        else:
            if merged and merged[-1][0] == "pause":
                merged[-1] = ("pause", max(float(merged[-1][1]), float(val)))
            else:
                merged.append((kind, val))
        i += 1

    while merged and merged[0][0] == "pause":
        merged.pop(0)
    while merged and merged[-1][0] == "pause":
        merged.pop()
    return merged


def _compute_tts_timeout(text: str, max_chars: int = 450) -> float:
    """Compute dynamic total Edge-TTS timeout (45s..300s) based on prepared chunk count."""
    chunks = prepare_tts_chunks(text, max_chars=max_chars)
    n_text = max(1, sum(1 for k, _ in chunks if k == "text"))
    return max(45.0, min(300.0, n_text * 20.0 + 15.0))

def check_audio_volume(audio_path: Path | str) -> float:
    """Run FFmpeg volumedetect to get max volume in dB.

    Returns:
        float dB value (e.g. -1.5, -60.0, -91.0). If detection fails, returns -91.0.
    """
    target = Path(audio_path)
    if not target.exists() or target.stat().st_size == 0:
        return -91.0

    cmd = ["ffmpeg", "-y", "-i", str(target.resolve()), "-af", "volumedetect", "-f", "null", "-"]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
    m = re.search(r"max_volume:\s*(-?[\d\.]+)\s*dB", res.stderr)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return -91.0

def _get_chunk_cache_path(text: str, voice_name: str, rate_str: str, pitch_str: str | None = None) -> Path:
    """Calculate deterministic cache path for a speech segment."""
    resolved_pitch = pitch_str or get_voice_pitch(voice_name)
    key = f"{text}_{voice_name}_{rate_str}_{resolved_pitch}".encode("utf-8")
    hash_hex = hashlib.sha256(key).hexdigest()
    return config.AUDIO_CACHE_DIR / "chunks" / f"chunk_{hash_hex}.wav"

STAND_IN_MARK = "_standin"


def stand_in_path(path: Path) -> Path:
    """Where the sound goes when the main voice service did not answer, so it is never taken for the real one."""
    return path.with_name(f"{path.stem}{STAND_IN_MARK}{path.suffix}")


def is_stand_in(path: Path | str | None) -> bool:
    return bool(path) and Path(str(path)).stem.endswith(STAND_IN_MARK)


async def _synthesize_edge_tts_single(
    text: str, voice_name: str, rate_str: str, out_wav: Path, pitch_str: str | None = None
) -> tuple[bool, bool]:
    """Synthesize a single continuous text chunk via Edge-TTS with Chunk Cache and up to 2 retries (3 attempts).
    Strict Voice Consistency: Never switches between male/female voices.

    Returns:
        tuple[bool, bool]: (success, was_cached)
    """
    clean_chunk = text.strip()
    if not clean_chunk:
        return False, False

    resolved_pitch = pitch_str or get_voice_pitch(voice_name)

    cache_path = _get_chunk_cache_path(clean_chunk, voice_name, rate_str, resolved_pitch)
    if cache_path.exists() and cache_path.stat().st_size > 500:
        if not validate_wav_file(cache_path, min_size=44):
            logger.warning(f"Removing corrupted chunk cache: {cache_path.name}")
            try:
                cache_path.unlink()
            except OSError:
                pass
        else:
            # Already validated before atomic commit; skip redundant ffmpeg volumedetect on cache HIT
            shutil.copy2(cache_path, out_wav)
            logger.info(f"Chunk Cache HIT: '{clean_chunk[:20]}' ({cache_path.name})")
            return True, True

    if _EDGE_VOICE_COOLDOWN.get(voice_name, 0.0) > time.time():
        return False, False

    import edge_tts

    for attempt in range(1, 4):
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp_mp3:
            tmp_mp3_path = Path(tmp_mp3.name)

        try:
            communicate = edge_tts.Communicate(clean_chunk, voice_name, rate=rate_str, pitch=resolved_pitch)
            await asyncio.wait_for(communicate.save(str(tmp_mp3_path)), timeout=25.0)

            if tmp_mp3_path.exists() and tmp_mp3_path.stat().st_size > 500:
                filter_chain = (
                    "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-55dB,"
                    "silenceremove=stop_periods=-1:stop_duration=0.35:stop_threshold=-55dB,"
                    f"{BROADCAST_VOICE_EQ_FILTER}"
                )
                cmd = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-i", str(tmp_mp3_path.resolve()),
                    "-af", filter_chain,
                    "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                    str(out_wav.resolve()),
                ]
                res = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, check=False, timeout=180)
                if res.returncode != 0 or not out_wav.exists() or out_wav.stat().st_size <= 500:
                    cmd_fallback = [
                        "ffmpeg", "-y", "-loglevel", "error",
                        "-i", str(tmp_mp3_path.resolve()),
                        "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                        str(out_wav.resolve()),
                    ]
                    await asyncio.to_thread(subprocess.run, cmd_fallback, capture_output=True, text=True, check=False, timeout=60)

                if out_wav.exists() and out_wav.stat().st_size > 500:
                    vol = await asyncio.to_thread(check_audio_volume, out_wav)
                    if vol >= -60.0:
                        cache_path.parent.mkdir(parents=True, exist_ok=True)
                        tmp_chunk = cache_path.parent / f"{cache_path.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
                        shutil.copy2(out_wav, tmp_chunk)
                        atomic_replace_wav(tmp_chunk, cache_path, min_size=44)
                        _EDGE_FAILURES.pop(voice_name, None)
                        return True, False
                    else:
                        logger.warning(f"Edge-TTS returned silent audio ({vol:.1f} dB) on attempt {attempt}/3")
        except asyncio.TimeoutError:
            logger.warning(f"Edge-TTS did not answer in 25 s for voice {voice_name}")
            break  # waiting twice more would only hold up the announcement
        except Exception as e:
            logger.warning(f"Edge-TTS attempt {attempt}/3 failed for voice {voice_name}: {e}")
        finally:
            if tmp_mp3_path.exists():
                try:
                    tmp_mp3_path.unlink()
                except Exception:
                    pass

        if attempt < 3:
            await asyncio.sleep(0.4 + 0.4 * attempt)

    _rest_voice(voice_name)
    return False, False

def _synthesize_gtts_single(
    text: str, speed: str, out_wav: Path, voice_name: str = "th-TH-PremwadeeNeural"
) -> bool:
    """Synthesize a single text chunk via gTTS with consistent cheerful voice calibration."""
    clean_chunk = text.strip()
    if not clean_chunk:
        return False

    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp_mp3:
        tmp_mp3_path = Path(tmp_mp3.name)

    try:
        from gtts import gTTS
        tts = gTTS(text=clean_chunk, lang="th")
        tts.save(str(tmp_mp3_path))

        if not tmp_mp3_path.exists() or tmp_mp3_path.stat().st_size < 100:
            return False

        norm_sp = _normalize_speed_key(speed)
        base_speed = 1.20 if norm_sp == "1.20x" else (0.92 if norm_sp == "0.92x" else (0.85 if norm_sp == "0.85x" else 1.0))
        is_male = "Niwat" in str(voice_name) or str(voice_name).lower() in ("male", "man", "ชาย")
        if is_male:
            pitch_factor = 0.86
            cheerful_tempo = min(1.85, max(0.65, (base_speed * 1.04) / pitch_factor))
            pitch_tempo_filter = f"aresample=44100,asetrate=44100*{pitch_factor:.2f},aresample=44100,atempo={cheerful_tempo:.3f}"
        else:
            cheerful_tempo = min(1.45, max(0.75, base_speed * 1.02))
            pitch_tempo_filter = f"aresample=44100,atempo={cheerful_tempo:.3f}"

        filter_chain = (
            "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-55dB,"
            "silenceremove=stop_periods=-1:stop_duration=0.35:stop_threshold=-55dB,"
            f"{pitch_tempo_filter},"
            f"{BROADCAST_VOICE_EQ_FILTER}"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(tmp_mp3_path.resolve()),
            "-filter:a", filter_chain,
            "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
            str(out_wav.resolve()),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
        if res.returncode != 0 or not out_wav.exists() or out_wav.stat().st_size <= 500:
            cmd_fallback = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(tmp_mp3_path.resolve()),
                "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
                str(out_wav.resolve()),
            ]
            subprocess.run(cmd_fallback, capture_output=True, text=True, check=False, timeout=60)

        if out_wav.exists() and out_wav.stat().st_size > 500:
            vol = check_audio_volume(out_wav)
            if vol >= -60.0:
                return True
        return False
    except Exception as e:
        logger.warning(f"gTTS chunk synthesis error: {e}")
        return False
    finally:
        if tmp_mp3_path.exists():
            try:
                tmp_mp3_path.unlink()
            except Exception:
                pass

def _synthesize_gtts(
    text: str, speed: str, out_wav: Path, voice_name: str = "th-TH-PremwadeeNeural"
) -> bool:
    """Synthesize Thai text via gTTS (Secondary Backup Engine) supporting pauses."""
    clean_text = text.strip()
    segments = prepare_tts_chunks(clean_text, max_chars=350)
    if not segments:
        return False

    if len(segments) == 1 and segments[0][0] == "text":
        return _synthesize_gtts_single(segments[0][1], speed, out_wav, voice_name=voice_name)

    with tempfile.TemporaryDirectory() as seg_dir:
        seg_dir_path = Path(seg_dir)
        part_wavs: list[Path] = []

        for idx, (kind, val) in enumerate(segments):
            if kind == "text":
                val_clean = str(val).strip()
                if not val_clean:
                    continue
                seg_wav = seg_dir_path / f"gtts_seg_{idx}.wav"
                ok = _synthesize_gtts_single(val_clean, speed, seg_wav, voice_name=voice_name)
                if not ok:
                    logger.warning(f"Failed to synthesize gTTS segment {idx}: '{val_clean}'")
                    return False
                part_wavs.append(seg_wav)
            elif kind == "pause":
                pause_wav = get_cached_silence_wav(duration=float(val))
                part_wavs.append(pause_wav)

        if not part_wavs:
            return False

        ok = assemble_audio_sequence(part_wavs, out_wav, use_loudnorm=False, channels=1, volume_percent=100)
        return ok and out_wav.exists() and out_wav.stat().st_size > 500

def _get_tts_max_concurrency() -> int:
    """Return bounded TTS synthesis concurrency (capped to 2 on Linux for 512MB RAM safety)."""
    is_linux = not config.IS_WINDOWS
    default_conc = 2 if is_linux else 4
    cfg_val = config.load_runtime_config().get("tts_max_concurrency")
    try:
        val = int(cfg_val) if cfg_val is not None else default_conc
    except Exception:
        val = default_conc
    max_cap = 2 if is_linux else 8
    return max(1, min(max_cap, val))


async def _synthesize_edge_tts(
    text: str, voice_name: str, rate_str: str, out_wav: Path, pitch_str: str | None = None
) -> bool:
    """Run Microsoft Edge-TTS with bounded parallel concurrency (max 2 on Linux, 4 on Windows) over prepared chunks and concatenate into out_wav."""
    resolved_pitch = pitch_str or get_voice_pitch(voice_name)
    segments = prepare_tts_chunks(text, max_chars=450)
    if not segments:
        return False

    if len(segments) == 1 and segments[0][0] == "text":
        ok, _ = await _synthesize_edge_tts_single(segments[0][1], voice_name, rate_str, out_wav, resolved_pitch)
        return ok

    with tempfile.TemporaryDirectory() as seg_dir:
        seg_dir_path = Path(seg_dir)
        max_conc = _get_tts_max_concurrency()
        sem = asyncio.Semaphore(max_conc)
        text_tasks: list[tuple[int, Path, asyncio.Task[tuple[bool, bool]]]] = []
        ordered_slots: list[tuple[int, str, Path]] = []

        async def _synth_bounded(val_clean: str, seg_wav: Path) -> tuple[bool, bool]:
            async with sem:
                return await _synthesize_edge_tts_single(
                    val_clean, voice_name, rate_str, seg_wav, resolved_pitch
                )

        for idx, (kind, val) in enumerate(segments):
            if kind == "text":
                val_clean = str(val).strip()
                if not val_clean:
                    continue
                seg_wav = seg_dir_path / f"speech_seg_{idx}.wav"
                task = asyncio.create_task(_synth_bounded(val_clean, seg_wav))
                text_tasks.append((idx, seg_wav, task))
                ordered_slots.append((idx, "text", seg_wav))
            elif kind == "pause":
                pause_wav = get_cached_silence_wav(duration=float(val))
                ordered_slots.append((idx, "pause", pause_wav))

        if text_tasks:
            results = await asyncio.gather(*(t for _, _, t in text_tasks), return_exceptions=True)
            for (idx, _, _), res in zip(text_tasks, results):
                if isinstance(res, Exception) or not res[0]:
                    logger.warning(f"Failed to synthesize segment {idx}: {res}")
                    return False

        part_wavs = [path for _, _, path in ordered_slots]
        if not part_wavs:
            return False

        ok = assemble_audio_sequence(part_wavs, out_wav, use_loudnorm=False, channels=1, volume_percent=100)
        return ok and out_wav.exists() and out_wav.stat().st_size > 1000

def _has_thai_sapi_voice() -> bool:
    """Verify if Windows SAPI has a genuine Thai voice installed."""
    if not (config.IS_WINDOWS and shutil.which("powershell")):
        return False
    try:
        ps_cmd = (
            "Add-Type -AssemblyName System.Speech; "
            "$voices = (New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices(); "
            "($voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'th*' }).Count"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, check=False, timeout=15)
        return res.returncode == 0 and int(res.stdout.strip() or "0") > 0
    except Exception:
        return False

def _synthesize_offline_fallback(text: str, out_wav: Path) -> str:
    """Offline Fallback Engine: Piper ONNX -> espeak-ng -> Built-in Emergency Synth.

    Never uses English SAPI voices for Thai text to prevent silent audio files.
    """
    clean_speech_text = re.sub(r"\[PAUSE:[0-9.]+\]", " ", text).strip()
    if not clean_speech_text:
        clean_speech_text = "ประกาศระบบ"

    piper_model_paths = [
        config.BASE_DIR / "models" / "th_TH-piper.onnx",
        Path("models/th_TH-piper.onnx"),
        config.BASE_DIR / "models" / "th_TH-mms_female-medium.onnx",
        Path("models/th_TH-mms_female-medium.onnx"),
        Path("/opt/orangepi-pa/models/th_TH-piper.onnx"),
    ]

    for m in piper_model_paths:
        if m.exists():
            piper_cmd = None
            if shutil.which("piper"):
                piper_cmd = ["piper", "--model", str(m), "--output_file", str(out_wav)]
            else:
                try:
                    import piper  # noqa: F401
                    piper_cmd = [sys.executable, "-m", "piper", "--model", str(m), "--output_file", str(out_wav)]
                except ImportError:
                    pass

            if piper_cmd:
                try:
                    p = subprocess.run(piper_cmd, input=clean_speech_text, text=True, capture_output=True, check=False, timeout=120)
                    if p.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 1000:
                        vol = check_audio_volume(out_wav)
                        if vol >= -60.0:
                            logger.info(f"Synthesized audio using Piper TTS (Offline, vol={vol:.1f} dB)")
                            return "piper-offline"
                except Exception as e:
                    logger.warning(f"Piper error: {e}")

    if shutil.which("espeak-ng"):
        try:
            cmd = ["espeak-ng", "-v", "th", "-w", str(out_wav), clean_speech_text]
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
            if res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 1000:
                vol = check_audio_volume(out_wav)
                if vol >= -60.0:
                    logger.info(f"Synthesized audio using espeak-ng (Offline, vol={vol:.1f} dB)")
                    return "espeak-offline"
        except Exception as e:
            logger.warning(f"espeak-ng error: {e}")

    if _has_thai_sapi_voice():
        try:
            ps_script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$thVoice = ($s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'th*' } | Select-Object -First 1).VoiceInfo.Name; "
                "$s.SelectVoice($thVoice); "
                "$s.SetOutputToWaveFile($env:PTC_TTS_OUT); "
                "$s.Speak($env:PTC_TTS_TEXT); "
                "$s.Dispose()"
            )
            ps_env = dict(os.environ)
            ps_env["PTC_TTS_TEXT"] = clean_speech_text
            ps_env["PTC_TTS_OUT"] = str(out_wav.resolve())
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                check=False,
                env=ps_env,
                timeout=60,
            )
            if res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 1000:
                vol = check_audio_volume(out_wav)
                if vol >= -60.0:
                    logger.info(f"Synthesized audio using Windows SAPI Thai Voice (vol={vol:.1f} dB)")
                    return "windows-sapi-offline"
        except Exception as e:
            logger.warning(f"Windows SAPI error: {e}")

    return ""

def _normalize_speed_key(speed: Any) -> str:
    """Normalize speed strings/numbers ('1.2x', 1.2, '1.20x') to canonical '1.20x' form."""
    raw = str(speed if speed is not None else "1.00x").strip().lower().rstrip("x")
    try:
        return f"{float(raw):.2f}x"
    except (TypeError, ValueError):
        return "1.00x"


_USUAL_PAUSES = (0.25, 1.50, 0.60, 1.00)


def _pause_key() -> str:
    """Empty for the usual pauses, so that sounds made earlier stay valid; other pauses need new files."""
    pauses = (POST_CHIME_PAUSE_SEC, INTER_ROUND_PAUSE_SEC, PRE_OUTRO_PAUSE_SEC, TRAILING_SILENCE_SEC)
    return "" if pauses == _USUAL_PAUSES else f"_p{pauses}"


def get_announcement_cache_path(
    text: str,
    voice_name: str,
    speed_key: str,
    pitch_str: str | None,
    use_chime: bool,
    repeats: int,
    rate_str: str | None = None,
    use_outro: bool = True,
    master_volume: int | None = None,
) -> Path:
    """Calculate deterministic SHA-256 cache path for a complete announcement.
    Incorporates text, voice, speed, calculated rate, pitch, chime, repeats, and use_outro to guarantee isolation.
    """
    norm_speed = _normalize_speed_key(speed_key)
    resolved_pitch = pitch_str if pitch_str is not None else get_voice_pitch(voice_name)
    resolved_rate = rate_str or resolve_voice_rate(voice_name, norm_speed)
    vol_pct = max(0, min(100, int(master_volume))) if master_volume is not None else get_master_volume_percent()
    key = f"{text}_{voice_name}_{norm_speed}_{resolved_rate}_{resolved_pitch}_{use_chime}_{repeats}_{use_outro}_v{vol_pct}{_pause_key()}".encode("utf-8")
    hash_hex = hashlib.sha256(key).hexdigest()
    return config.AUDIO_CACHE_DIR / f"announcement_{hash_hex}.wav"

def synthesize_announcement(
    text: str,
    voice: str = "female",
    speed: Any = "1.00x",
    use_chime: bool = True,
    repeats: int = 1,
    force_fallback: bool = False,
    output_file: Path | str | None = None,
    pitch: str | None = None,
    use_outro: bool = True,
    source_audio_path: Path | str | None = None,
) -> dict[str, Any]:
    """Complete Thai TTS Synthesis & Audio Mastering Pipeline.

    Returns:
        dict containing audio_path, audio_duration, audio_size, audio_hash, engine_used, is_valid.
    """
    clean_text = preprocess_thai_text(text).strip() if text else ""
    src_path = Path(source_audio_path) if source_audio_path else None

    if src_path:
        if not src_path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์เสียงต้นฉบับ: {src_path}")
        clean_text = clean_text or src_path.stem
        voice_name = "custom_audio"
        resolved_pitch = "+0Hz"
        rate_str = "+0%"
        speed_key = "1.00x"
    else:
        voice_str = str(voice).strip()
        if voice_str in ("th-TH-PremwadeeNeural", "th-TH-NiwatNeural"):
            voice_name = voice_str
        elif voice_str.lower() in ("female", "woman", "หญิง"):
            voice_name = "th-TH-PremwadeeNeural"
        elif voice_str.lower() in ("male", "man", "ชาย"):
            voice_name = "th-TH-NiwatNeural"
        else:
            voice_name = VOICE_MAP.get(voice_str.lower(), VOICE_MAP["female"])

        clean_text = adjust_polite_particle(clean_text, voice_name).strip()
        if not clean_text:
            raise ValueError("ข้อความประกาศว่างเปล่า ไม่สามารถสังเคราะห์เสียงได้")

        rate_str = resolve_voice_rate(voice_name, speed)
        speed_key = _normalize_speed_key(speed)
        resolved_pitch = get_voice_pitch(voice_name, pitch)

    total_repeats = max(1, min(3, repeats))
    vol_pct = get_master_volume_percent()

    if src_path:
        mtime = src_path.stat().st_mtime
        cache_key = f"custom_{src_path.name}_{mtime}_{use_chime}_{total_repeats}_{use_outro}_v{vol_pct}{_pause_key()}"
        cache_hash = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16]
        cached_final_path = config.AUDIO_CACHE_DIR / f"announcement_custom_{cache_hash}.wav"
    else:
        cached_final_path = get_announcement_cache_path(
            clean_text, voice_name, speed_key, resolved_pitch, use_chime, total_repeats, rate_str=rate_str, use_outro=use_outro, master_volume=vol_pct
        )
    out_path = Path(output_file) if output_file else cached_final_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not force_fallback and out_path.exists() and out_path.stat().st_size > 10240:
        if not validate_wav_file(out_path, min_size=10240):
            logger.warning(f"Removing corrupted announcement cache: {out_path.name}")
            try:
                out_path.unlink()
            except OSError:
                pass
        else:
            # Fast-Path Cache HIT: return real file SHA-256 (cached in RAM by path+size+mtime_ns)
            with wave.open(str(out_path), "rb") as wf:
                dur = wf.getnframes() / float(wf.getframerate())
            if dur > 0.5:
                st = out_path.stat()
                real_hash = _get_real_file_sha256(out_path, st)
                logger.info(f"Announcement Cache HIT ({voice_name}, pitch={resolved_pitch}): {out_path.name}")
                return {
                    "audio_path": str(out_path.resolve()),
                    "audio_duration": round(dur, 2),
                    "audio_size": st.st_size,
                    "audio_hash": real_hash,
                    "audio_volume_max": -1.0,
                    "engine_used": "custom_audio" if src_path else "edge-tts",
                    "is_valid": True,
                }

    if src_path and not use_chime and not use_outro and total_repeats == 1:
        try:
            with wave.open(str(src_path), "rb") as win:
                chans = win.getnchannels()
                sampwidth = win.getsampwidth()
                framerate = win.getframerate()
                nframes = win.getnframes()
                dur = round(nframes / float(framerate), 2)
            if sampwidth == 2 and framerate == 44100 and chans in (1, 2) and dur > 0.5:
                # Zero-copy direct return for already-mono 44.1kHz WAV (saves 25-50MB eMMC write & seconds on 5-min files!)
                if chans == 1 and output_file is None:
                    st = src_path.stat()
                    real_hash = _get_real_file_sha256(src_path, st)
                    logger.info(f"Zero-Copy Fast-Path audio ready: {src_path.name} ({dur}s)")
                    return {
                        "audio_path": str(src_path.resolve()),
                        "audio_duration": dur,
                        "audio_size": st.st_size,
                        "audio_hash": real_hash,
                        "audio_volume_max": -1.0,
                        "engine_used": "custom_audio",
                        "is_valid": True,
                    }
                tmp_fast = out_path.parent / f"{out_path.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
                if chans == 1:
                    shutil.copy2(src_path, tmp_fast)
                else:
                    # C-level FFmpeg stereo->mono downmix (200x faster than pure-Python sample loop on Orange Pi!)
                    res_conv = subprocess.run(
                        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src_path), "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(tmp_fast)],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    if res_conv.returncode != 0 or not tmp_fast.exists():
                        raise RuntimeError(f"FFmpeg stereo->mono fast-path failed: {res_conv.stderr.strip()}")
                if atomic_replace_wav(tmp_fast, out_path, min_size=44):
                    st = out_path.stat()
                    real_hash = _get_real_file_sha256(out_path, st)
                    logger.info(f"Fast-Path announcement audio committed: {out_path.name}")
                    return {
                        "audio_path": str(out_path.resolve()),
                        "audio_duration": dur,
                        "audio_size": st.st_size,
                        "audio_hash": real_hash,
                        "audio_volume_max": -1.0,
                        "engine_used": "custom_audio",
                        "is_valid": True,
                    }
        except Exception as e_fast:
            logger.debug(f"Fast-path bypassed to full mastering pipeline: {e_fast}")

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_dir_path = Path(temp_dir)
        raw_speech_wav = temp_dir_path / "raw_speech.wav"
        engine_used = ""

        if src_path:
            raw_speech_wav = src_path
            engine_used = "custom_audio"

        if not engine_used and not force_fallback:
            async def _run_synth_coro():
                try:
                    return await _synthesize_edge_tts(clean_text, voice_name, rate_str, raw_speech_wav, resolved_pitch)
                except TypeError:
                    return await _synthesize_edge_tts(clean_text, voice_name, rate_str, raw_speech_wav)

            try:
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None

                edge_timeout = _compute_tts_timeout(clean_text)
                with _EDGE_SYNTH_LOCK:
                    if running_loop and running_loop.is_running():
                        import concurrent.futures
                        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                        try:
                            def _run_in_thread() -> bool:
                                t_loop = asyncio.new_event_loop()
                                asyncio.set_event_loop(t_loop)
                                try:
                                    return t_loop.run_until_complete(
                                        asyncio.wait_for(_run_synth_coro(), timeout=edge_timeout)
                                    )
                                finally:
                                    t_loop.close()
                            fut = pool.submit(_run_in_thread)
                            succeeded = fut.result(timeout=edge_timeout + 5.0)
                        finally:
                            pool.shutdown(wait=False, cancel_futures=True)
                    else:
                        new_loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(new_loop)
                        try:
                            succeeded = new_loop.run_until_complete(
                                asyncio.wait_for(_run_synth_coro(), timeout=edge_timeout)
                            )
                        finally:
                            new_loop.close()

                if succeeded and raw_speech_wav.exists() and raw_speech_wav.stat().st_size > 500:
                    engine_used = "edge-tts"
            except Exception as e:
                logger.warning(f"Tier 1 (Edge-TTS) failed: {e}")

        if not engine_used:
            try:
                logger.info("Switching to Tier 2 (Secondary Backup: gTTS Thai)...")
                gtts_ok = _synthesize_gtts(clean_text, speed, raw_speech_wav, voice_name=voice_name)
                if gtts_ok and raw_speech_wav.exists() and raw_speech_wav.stat().st_size > 500:
                    engine_used = "gtts-thai"
                    logger.info("Tier 2 (gTTS Thai) synthesis successful.")
            except Exception as e:
                logger.warning(f"Tier 2 (gTTS Thai) failed: {e}")

        if not engine_used:
            try:
                logger.info("Switching to Tier 3 (Offline Backup: Piper / espeak-ng)...")
                offline_engine = _synthesize_offline_fallback(clean_text, raw_speech_wav)
                if offline_engine and raw_speech_wav.exists() and raw_speech_wav.stat().st_size > 500:
                    engine_used = offline_engine
                    logger.info(f"Tier 3 (Offline Backup) synthesis successful via {offline_engine}.")
            except Exception as e:
                logger.warning(f"Tier 3 (Offline Backup) failed: {e}")

        if not engine_used:
            logger.error("All 3 Thai TTS tiers failed to synthesize speech audio.")
            raise RuntimeError("ไม่สามารถสังเคราะห์เสียงพูดได้ กรุณาตรวจสอบการเชื่อมต่ออินเทอร์เน็ต")

        if engine_used not in ("custom_audio", "edge-tts") and not force_fallback and not output_file:
            out_path = stand_in_path(out_path)

        chime_file = ensure_chime_file(config.AUDIO_CACHE_DIR / "chime_intro.wav")
        silence_post_chime = get_cached_silence_wav(POST_CHIME_PAUSE_SEC)
        silence_inter_round = get_cached_silence_wav(INTER_ROUND_PAUSE_SEC)
        silence_pre_outro = get_cached_silence_wav(PRE_OUTRO_PAUSE_SEC)
        silence_trailing = get_cached_silence_wav(TRAILING_SILENCE_SEC)

        inputs: list[Path] = []
        if use_chime:
            inputs.append(chime_file)
            inputs.append(silence_post_chime)

        total_repeats = max(1, min(3, repeats))
        for r in range(total_repeats):
            if r > 0:
                inputs.append(silence_inter_round)
            inputs.append(raw_speech_wav)

        if use_outro:
            chime_outro_file = ensure_outro_chime_file(config.AUDIO_CACHE_DIR / "chime_outro.wav")
            inputs.append(silence_pre_outro)
            inputs.append(chime_outro_file)

        inputs.append(silence_trailing)

        ok = assemble_audio_sequence(inputs, out_path, use_loudnorm=True, channels=1, volume_percent=vol_pct)
        if not ok or not out_path.exists():
            raise RuntimeError("Failed to atomically assemble mastered announcement WAV file.")

    if not out_path.exists():
        raise RuntimeError("Master WAV file generation failed.")

    file_size = out_path.stat().st_size
    with wave.open(str(out_path), "rb") as wf:
        n_frames = wf.getnframes()
        framerate = wf.getframerate()
        duration = n_frames / float(framerate)

    hasher = hashlib.sha256()
    with open(out_path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    file_hash = hasher.hexdigest()

    max_vol = check_audio_volume(out_path)
    if max_vol < -60.0 and vol_pct > 0:
        out_path.unlink(missing_ok=True)
        raise ValueError(
            f"Pre-Flight Audio Validation FAILED: Audio is completely silent "
            f"(max_volume={max_vol:.1f} dB < -60.0 dB required)"
        )

    is_valid = (file_size > 10240) and (duration > 0.5)

    if not is_valid:
        out_path.unlink(missing_ok=True)
        raise ValueError(
            f"Pre-Flight Audio Validation FAILED: Size={file_size} bytes (required > 10240), "
            f"Duration={duration:.2f}s (required > 0.5s)"
        )

    return {
        "audio_path": str(out_path.resolve()),
        "audio_duration": round(duration, 2),
        "audio_size": file_size,
        "audio_hash": file_hash,
        "audio_volume_max": round(max_vol, 1),
        "engine_used": engine_used,
        "is_valid": is_valid,
    }
