"""Orange Pi PC Plus Audio Driver & Playback Controller.

Handles:
- ALSA Device Auto-Discovery (`aplay -l` parser for 3.5mm onboard codec and USB Audio fallback)
  ensuring proper speaker connection even if ALSA Card IDs shift on Orange Pi reboot.
- Cross-platform playback (Linux ALSA plughw with Auto-Retry on busy device; Windows ffplay/winsound).
- Non-blocking execution: playback and busy retries run in dedicated background threads without hanging the main loop.
- Anti-Pop / DAC Pre-Wake: Generates and streams Zero-PCM silence (with atomic file caching) to wake up the DAC.
- Emergency Audio Stop: Instantly terminates active playback and cancels retries.
"""

import asyncio
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any
import uuid
import wave

from app.core import config

logger = logging.getLogger("OrangePiPA.Audio")

def validate_wav_file(path: Path | str, min_size: int = 44) -> bool:
    """Validate WAV file integrity: size >= min_size, valid RIFF/WAVE header, and readable wave stream."""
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
    """Validate temporary WAV file integrity and atomically commit to target_path via os.replace."""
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

def is_standard_pcm_wav(
    file_path: Path | str,
    target_channels: int = 2,
    target_rate: int = 44100,
    target_width: int = 2,
) -> bool:
    """Fast-Path check: Verify if file is already a valid PCM 16-bit 44.1kHz WAV.

    Allows skipping redundant FFmpeg subprocess conversions on Orange Pi PC Plus.
    """
    p = Path(file_path)
    if not p.is_file() or p.stat().st_size <= 44:
        return False
    try:
        with wave.open(str(p), "rb") as wf:
            chans = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            channel_match = (chans == target_channels) if target_channels else (chans in (1, 2))
            return channel_match and (width == target_width) and (rate == target_rate)
    except Exception:
        return False

def convert_to_standard_wav(input_path: Path | str, output_path: Path | str) -> float:
    """Convert any audio file to standard 44.1kHz 16-bit 2-channel Stereo WAV.

    Fast-Path Optimization (reduces CPU/RAM and disk I/O on Orange Pi PC Plus):
    1. If already 44.1kHz 16-bit Stereo WAV: directly atomic copy without running FFmpeg.
    2. If 44.1kHz 16-bit Mono WAV: convert mono to stereo via in-memory byte duplication (no FFmpeg).
    3. Otherwise: invoke FFmpeg to convert.
    """
    inp = Path(input_path)
    outp = Path(output_path)
    outp.parent.mkdir(parents=True, exist_ok=True)

    if not inp.is_file() or inp.stat().st_size <= 44:
        raise ValueError(f"Invalid input audio file: {inp}")

    if is_standard_pcm_wav(inp, target_channels=2, target_rate=44100, target_width=2):
        tmp_out = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
        shutil.copy2(inp, tmp_out)
        atomic_replace_wav(tmp_out, outp, min_size=44)
        with wave.open(str(outp), "rb") as wf:
            return round(wf.getnframes() / float(wf.getframerate()), 2)

    if is_standard_pcm_wav(inp, target_channels=1, target_rate=44100, target_width=2):
        try:
            from array import array
            with wave.open(str(inp), "rb") as win:
                raw_frames = win.readframes(win.getnframes())
                nframes = win.getnframes()
            mono = array("h")
            mono.frombytes(raw_frames)
            stereo = array("h", [0]) * (len(mono) * 2)
            stereo[0::2] = mono
            stereo[1::2] = mono
            tmp_out = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
            with wave.open(str(tmp_out), "wb") as wout:
                wout.setnchannels(2)
                wout.setsampwidth(2)
                wout.setframerate(44100)
                wout.writeframes(stereo.tobytes())
            atomic_replace_wav(tmp_out, outp, min_size=44)
            return round(nframes / 44100.0, 2)
        except Exception:
            pass  # Fall through to FFmpeg if in-memory conversion fails

    tmp_out = outp.parent / f"{outp.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(inp.resolve()),
        "-acodec", "pcm_s16le", "-ar", "44100", "-ac", "2",
        "-f", "wav",
        str(tmp_out.resolve()),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
    if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 44:
        atomic_replace_wav(tmp_out, outp, min_size=44)
        with wave.open(str(outp), "rb") as wf:
            return round(wf.getnframes() / float(wf.getframerate()), 2)
    else:
        if tmp_out.exists():
            tmp_out.unlink(missing_ok=True)
        raise ValueError(f"FFmpeg audio conversion failed: {proc.stderr}")

async def async_convert_to_standard_wav(input_path: Path | str, output_path: Path | str) -> float:
    """Non-blocking async version of convert_to_standard_wav for unified pipeline."""
    return await asyncio.to_thread(convert_to_standard_wav, Path(input_path), Path(output_path))

def generate_zero_pcm_wav(
    output_path: Path | str,
    duration: float = 4.5,
    sample_rate: int = 44100,
) -> Path:
    """Generate a clean 16-bit 44.1kHz mono Zero-PCM silence WAV file using atomic write.

    Used at T-5s before speech to wake up the DAC and stabilize audio path without popping.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f"{path.stem}_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.wav"

    num_samples = int(duration * sample_rate)
    silence_frames = b"\x00\x00" * num_samples  # 16-bit = 2 bytes of zero per sample

    with wave.open(str(tmp_path), "wb") as wf:
        wf.setnchannels(1)       # Mono
        wf.setsampwidth(2)       # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(silence_frames)

    atomic_replace_wav(tmp_path, path, min_size=44)
    return path

def parse_aplay_l(stdout_text: str) -> list[dict[str, Any]]:
    """Parse `aplay -l` standard output into structured audio device objects.

    Handles cards on Orange Pi H3 (sun8i-codec, Codec, audiocodec) and USB Sound Cards (CM108, C-Media).
    """
    devices: list[dict[str, Any]] = []
    pattern = re.compile(
        r"^card\s+(\d+):\s*([^\[]+)\[([^\]]*)\],\s*device\s+(\d+):\s*([^\[]+)\[([^\]]*)\]",
        re.MULTILINE,
    )
    for match in pattern.finditer(stdout_text):
        card_num = int(match.group(1))
        card_id = match.group(2).strip()
        card_name = match.group(3).strip()
        device_num = int(match.group(4))
        dev_id = match.group(5).strip()
        dev_name = match.group(6).strip()

        combined_text = f"{card_id} {card_name} {dev_id} {dev_name}".lower()

        is_hdmi = "hdmi" in combined_text
        is_usb = any(k in combined_text for k in ("usb", "cm108", "c-media", "pnp")) and not is_hdmi
        is_onboard = (
            any(k in combined_text for k in ("codec", "audiocodec", "sun8i", "sunxi", "analog", "h3 audio"))
            and not is_hdmi
            and not is_usb
        )

        devices.append({
            "card_num": card_num,
            "card_id": card_id,
            "card_name": card_name,
            "device_num": device_num,
            "device_id": dev_id,
            "device_name": dev_name,
            "is_onboard_codec": is_onboard,
            "is_usb": is_usb,
            "is_hdmi": is_hdmi,
            "device_str": f"plughw:{card_num},{device_num}",
            "hw_id_str": f"plughw:CARD={card_id},DEV={device_num}",
        })
    return devices

def detect_alsa_device(aplay_output: str | None = None, preferred: str = "onboard") -> str:
    """Auto-discover ALSA playback device from `aplay -l`.

    Prioritizes 3.5mm onboard audio codec with fallback to USB Sound Card (CM108)
    (or USB soundcard with fallback to 3.5mm codec if preferred="usb"),
    ensuring correct speaker connection even if ALSA Card IDs shift on Orange Pi reboot.
    """
    if aplay_output is None:
        try:
            res = subprocess.run(["aplay", "-l"], capture_output=True, text=True, check=False, timeout=10)
            if res.returncode == 0:
                aplay_output = res.stdout
            else:
                logger.warning(f"aplay -l returned code {res.returncode}: {res.stderr}")
                aplay_output = ""
        except Exception as e:
            logger.warning(f"Error executing aplay -l: {e}")
            aplay_output = ""

    devices = parse_aplay_l(aplay_output)
    if not devices:
        logger.info("No ALSA devices discovered. Falling back to 'default'.")
        return "default"

    onboard_devs = [d for d in devices if d["is_onboard_codec"]]
    usb_devs = [d for d in devices if d["is_usb"]]

    if preferred == "onboard":
        if onboard_devs:
            chosen = onboard_devs[0]
            logger.info(
                f"[ALSA AUTO-DISCOVERY] Selected 3.5mm onboard codec: card {chosen['card_num']} "
                f"({chosen['card_id']} - {chosen['card_name']}) -> {chosen['device_str']}"
            )
            return chosen["device_str"]
        if usb_devs:
            chosen = usb_devs[0]
            logger.info(
                f"[ALSA AUTO-DISCOVERY] Fallback to USB Sound Card: card {chosen['card_num']} "
                f"({chosen['card_id']} - {chosen['card_name']}) -> {chosen['device_str']}"
            )
            return chosen["device_str"]
    else:  # preferred == "usb"
        if usb_devs:
            chosen = usb_devs[0]
            logger.info(
                f"[ALSA AUTO-DISCOVERY] Selected USB Sound Card: card {chosen['card_num']} "
                f"({chosen['card_id']} - {chosen['card_name']}) -> {chosen['device_str']}"
            )
            return chosen["device_str"]
        if onboard_devs:
            chosen = onboard_devs[0]
            logger.info(
                f"[ALSA AUTO-DISCOVERY] Fallback to 3.5mm onboard codec: card {chosen['card_num']} "
                f"({chosen['card_id']} - {chosen['card_name']}) -> {chosen['device_str']}"
            )
            return chosen["device_str"]

    non_hdmi = [d for d in devices if not d["is_hdmi"]]
    if non_hdmi:
        chosen = non_hdmi[0]
        logger.info(f"[ALSA AUTO-DISCOVERY] Selected non-HDMI device: {chosen['device_str']}")
        return chosen["device_str"]

    logger.info("[ALSA AUTO-DISCOVERY] Only HDMI or unrecognized devices found. Using 'default'.")
    return "default"

class AudioDriver:
    """Cross-platform Audio Playback Driver with ALSA Auto-Discovery, Auto-Retry on busy, and Emergency Stop."""

    def __init__(self, preferred_device: str = "onboard") -> None:
        self._current_process: subprocess.Popen[Any] | None = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._playback_thread: threading.Thread | None = None
        self._preferred_device = preferred_device
        self._alsa_device: str | None = None
        self._master_volume: int = 80
        self._board_muted: bool = False

        if not config.SIMULATION:
            self._alsa_device = detect_alsa_device(preferred=self._preferred_device)
            self._apply_linux_alsa_volume(self._master_volume)
        else:
            logger.info("Initializing Audio Driver in SIMULATION mode (Windows)")

    def get_master_volume(self) -> int:
        return self._master_volume

    def set_master_volume(self, volume_percent: int) -> int:
        clamped = max(0, min(100, int(volume_percent)))
        self._master_volume = clamped
        if not config.SIMULATION:
            self._apply_linux_alsa_volume(clamped)
        return self._master_volume

    def _alsa_card_args(self) -> tuple[list[str], int]:
        dev = self._alsa_device or ""
        if "hw:" in dev:
            card_part = dev.split("hw:", 1)[1].split(",", 1)[0].strip()
            if card_part.isdigit():
                return ["-c", card_part], int(card_part)
        return ["-c", "0"], 0

    @staticmethod
    def _parse_amixer_volume(stdout: str) -> tuple[int | None, int | None]:
        pct_match = re.search(r"\[(\d{1,3})%\]", stdout or "")
        step_match = re.search(r"(?:Mono|Front Left|Playback):\s*(\d+)\s*\[", stdout or "")
        pct = int(pct_match.group(1)) if pct_match else None
        step = int(step_match.group(1)) if step_match else None
        return pct, step

    @staticmethod
    def _parse_amixer_switch(stdout: str) -> bool | None:
        m = re.search(r"\[(on|off)\]", stdout or "", re.IGNORECASE)
        if not m:
            return None
        return m.group(1).lower() == "off"

    def _apply_linux_alsa_volume(self, volume_percent: int) -> bool:
        if config.SIMULATION or not shutil.which("amixer"):
            return False
        hw_vol = max(0, min(100, int(volume_percent)))
        card_arg, _ = self._alsa_card_args()
        for control in ("Lineout volume control", "Line Out", "DAC", "PCM", "Master", "Speaker"):
            try:
                res = subprocess.run(
                    ["amixer", *card_arg, "sset", control, f"{hw_vol}%"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=3,
                )
                if res.returncode == 0:
                    return True
            except Exception:
                continue
        return False

    def get_board_alsa_status(self) -> dict[str, Any]:
        """Read current ALSA board mixer volume and mute state (or simulated state on Windows)."""
        if config.SIMULATION or not shutil.which("amixer"):
            return {
                "volume_percent": self._master_volume,
                "muted": self._board_muted,
                "control": "Lineout volume control (SIM)",
                "card": 0,
                "raw_step": round(self._master_volume * 31 / 100),
                "hardware_verified": False,
                "simulation": True,
            }

        card_arg, card_idx = self._alsa_card_args()
        active_control = None
        vol_pct = self._master_volume
        raw_step = None
        hw_ok = False

        for control in ("Lineout volume control", "Line Out", "DAC", "PCM", "Master", "Speaker"):
            try:
                res = subprocess.run(
                    ["amixer", *card_arg, "get", control],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=3,
                )
                if res.returncode == 0:
                    active_control = control
                    pct, step = self._parse_amixer_volume(res.stdout)
                    if pct is not None:
                        vol_pct = pct
                        self._master_volume = pct
                    raw_step = step
                    hw_ok = True
                    break
            except Exception:
                continue

        muted = self._board_muted
        try:
            sw = subprocess.run(
                ["amixer", *card_arg, "get", "Audio lineout"],
                capture_output=True,
                text=True,
                check=False,
                timeout=3,
            )
            if sw.returncode == 0:
                parsed_mute = self._parse_amixer_switch(sw.stdout)
                if parsed_mute is not None:
                    muted = parsed_mute
                    self._board_muted = muted
        except Exception:
            pass

        return {
            "volume_percent": vol_pct,
            "muted": muted,
            "control": active_control or "unknown",
            "card": card_idx,
            "raw_step": raw_step,
            "hardware_verified": hw_ok,
            "simulation": False,
        }

    def set_board_alsa_volume(self, volume_percent: int, muted: bool | None = None) -> dict[str, Any]:
        """Set ALSA board mixer volume & optional mute switch, returning verified readback."""
        clamped = max(0, min(100, int(volume_percent)))
        self._master_volume = clamped
        if muted is not None:
            self._board_muted = bool(muted)

        if config.SIMULATION or not shutil.which("amixer"):
            return {
                "applied": True,
                "volume_percent": self._master_volume,
                "muted": self._board_muted,
                "control": "Lineout volume control (SIM)",
                "card": 0,
                "raw_step": round(self._master_volume * 31 / 100),
                "hardware_verified": False,
                "simulation": True,
            }

        card_arg, card_idx = self._alsa_card_args()
        applied = False
        active_control = None
        read_pct = clamped
        raw_step = None

        for control in ("Lineout volume control", "Line Out", "DAC", "PCM", "Master", "Speaker"):
            try:
                res = subprocess.run(
                    ["amixer", *card_arg, "sset", control, f"{clamped}%"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=3,
                )
                if res.returncode == 0:
                    applied = True
                    active_control = control
                    pct, step = self._parse_amixer_volume(res.stdout)
                    if pct is not None:
                        read_pct = pct
                        self._master_volume = pct
                    raw_step = step
                    break
            except Exception:
                continue

        if muted is not None:
            switch_val = "off" if muted else "on"
            try:
                sw = subprocess.run(
                    ["amixer", *card_arg, "sset", "Audio lineout", switch_val],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=3,
                )
                if sw.returncode == 0:
                    parsed_mute = self._parse_amixer_switch(sw.stdout)
                    if parsed_mute is not None:
                        self._board_muted = parsed_mute
            except Exception:
                pass

        return {
            "applied": applied,
            "volume_percent": read_pct,
            "muted": self._board_muted,
            "control": active_control or "unknown",
            "card": card_idx,
            "raw_step": raw_step,
            "hardware_verified": applied,
            "simulation": False,
        }

    def detect_device(self, preferred: str | None = None) -> str:
        """Run ALSA device auto-discovery and update cached device."""
        pref = preferred or self._preferred_device
        self._alsa_device = detect_alsa_device(preferred=pref)
        return self._alsa_device

    def get_active_device(self) -> str:
        """Return the active ALSA device, running auto-discovery if needed."""
        if not self._alsa_device:
            self.detect_device()
        return self._alsa_device or "default"

    def refresh_device(self) -> str:
        """Force re-discovery of ALSA playback device (e.g. if card indices shifted)."""
        return self.detect_device()

    def play_wav(
        self,
        wav_path: Path | str,
        max_retries: int = 5,
        retry_delay_sec: float = 0.25,
    ) -> bool:
        """Play a WAV file non-blocking with automatic retry when audio device is busy.

        Guarantees the main loop is never blocked by running playback in a dedicated daemon thread.
        """
        target_file = Path(wav_path)
        if not target_file.exists():
            logger.error(f"Cannot play: File {target_file} not found")
            return False

        with self._lock:
            self._stop_current_process_locked()
            # Dedicated per-playback stop token prevents old worker from seeing cleared shared event
            worker_stop = threading.Event()
            self._stop_event = worker_stop

            self._playback_thread = threading.Thread(
                target=self._playback_worker,
                args=(target_file, max_retries, retry_delay_sec, worker_stop),
                daemon=True,
                name="AudioPlaybackWorker",
            )
            self._playback_thread.start()
            return True

    def _playback_worker(
        self,
        target_file: Path,
        max_retries: int,
        retry_delay_sec: float,
        stop_token: threading.Event | None = None,
    ) -> None:
        """Background thread executing playback with Auto-Retry when audio device is busy."""
        stop_ev = stop_token if stop_token is not None else self._stop_event
        if config.SIMULATION:
            self._play_windows_simulation(target_file, stop_ev=stop_ev)
            return

        device = self.get_active_device()
        self._apply_linux_alsa_volume(self._master_volume)
        attempt = 0

        while attempt <= max_retries and not stop_ev.is_set():
            attempt += 1
            cmd = ["aplay", "-D", device, "--", str(target_file)]
            proc: subprocess.Popen[Any] | None = None
            stderr_file = None
            try:
                import tempfile
                stderr_file = tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace")
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                )
                with self._lock:
                    if stop_ev.is_set():
                        try:
                            proc.terminate()
                            proc.wait(timeout=0.3)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=0.5)
                            except Exception:
                                pass
                        break
                    self._current_process = proc

                # Wait up to 0.25s to detect immediate ALSA busy/error exit without blocking stderr pipe
                startup_deadline = time.monotonic() + 0.25
                while proc.poll() is None and time.monotonic() < startup_deadline:
                    if stop_ev.is_set():
                        break
                    time.sleep(0.02)

                if stop_ev.is_set():
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                            proc.wait(timeout=0.5)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=0.5)
                            except Exception:
                                pass
                    break

                if proc.poll() is not None:
                    stderr_file.seek(0)
                    err_msg = stderr_file.read().strip()
                    if proc.returncode != 0:
                        is_busy = any(
                            b in err_msg.lower() for b in ("busy", "ebusy", "resource busy", "device busy")
                        ) or proc.returncode == 1

                        if is_busy and attempt <= max_retries:
                            logger.warning(
                                f"[AUDIO BUSY] Device {device} is busy on attempt {attempt}/{max_retries}. "
                                f"Retrying in {retry_delay_sec:.2f}s without blocking main loop..."
                            )
                            device = self.refresh_device()
                            if stop_ev.wait(timeout=retry_delay_sec):
                                break
                            continue
                        else:
                            logger.error(f"[AUDIO ERROR] aplay failed with code {proc.returncode}: {err_msg}")
                            break
                    else:
                        logger.info(f"[AUDIO] Finished short ALSA playback: {target_file.name} on {device}")
                        break
                else:
                    logger.info(f"[AUDIO] Started ALSA playback: {target_file.name} on {device}")
                    while proc.poll() is None:
                        if stop_ev.is_set():
                            try:
                                proc.terminate()
                                proc.wait(timeout=0.5)
                            except Exception:
                                try:
                                    proc.kill()
                                    proc.wait(timeout=0.5)
                                except Exception:
                                    pass
                            break
                        time.sleep(0.05)
                    logger.info(
                        f"[AUDIO] Finished ALSA playback: {target_file.name} on {device} (rc={proc.returncode})"
                    )
                    break
            except Exception as e:
                logger.error(f"[AUDIO] Playback exception: {e}")
                break
            finally:
                if stderr_file is not None:
                    try:
                        stderr_file.close()
                    except Exception:
                        pass
                if proc is not None:
                    with self._lock:
                        if self._current_process is proc:
                            self._current_process = None

    def _play_windows_simulation(self, target_file: Path, stop_ev: threading.Event | None = None) -> None:
        """Windows simulation playback helper using ffplay or winsound."""
        ev = stop_ev if stop_ev is not None else self._stop_event
        proc: subprocess.Popen[Any] | None = None
        try:
            if shutil.which("ffplay"):
                cmd = [
                    "ffplay",
                    "-nodisp",
                    "-autoexit",
                    "-volume",
                    str(min(100, self._master_volume)),
                    "-loglevel",
                    "quiet",
                    str(target_file),
                ]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                with self._lock:
                    if ev.is_set():
                        try:
                            proc.terminate()
                            proc.wait(timeout=0.3)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=0.5)
                            except Exception:
                                pass
                        return
                    self._current_process = proc
                logger.info(f"[AUDIO SIMULATION] Started ffplay: {target_file.name}")
                while proc.poll() is None:
                    if ev.is_set():
                        try:
                            proc.terminate()
                            proc.wait(timeout=0.5)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=0.5)
                            except Exception:
                                pass
                        break
                    time.sleep(0.05)
            else:
                import winsound
                try:
                    winsound.PlaySound(str(target_file), winsound.SND_FILENAME)
                except Exception:
                    pass
        except Exception as e:
            logger.error(f"Simulation playback error: {e}")
        finally:
            if proc is not None:
                with self._lock:
                    if self._current_process is proc:
                        self._current_process = None

    def play_zero_pcm_warm(self, duration: float = 4.5) -> bool:
        """Stream Zero-PCM silence to wake up DAC before speech.

        Optimized for Orange Pi eMMC: reuses cached Zero-PCM WAV file when valid
        instead of generating redundant writes to disk on every broadcast.
        """
        cache_dir = config.AUDIO_CACHE_DIR
        cache_dir.mkdir(parents=True, exist_ok=True)
        zero_file = cache_dir / f"_zero_pcm_warm_{duration:.2f}s.wav"

        expected_frames = int(duration * 44100)
        expected_size = 44 + (expected_frames * 2)  # 16-bit mono

        if not zero_file.exists() or abs(zero_file.stat().st_size - expected_size) > 4:
            generate_zero_pcm_wav(zero_file, duration=duration)
            logger.info(f"[AUDIO] Generated and cached Zero-PCM silence ({duration}s)...")
        else:
            logger.debug(f"[AUDIO] Reusing cached Zero-PCM silence ({duration}s)...")

        return self.play_wav(zero_file)

    def is_playing(self) -> bool:
        """Check if audio is currently playing or actively retrying."""
        with self._lock:
            if self._stop_event.is_set():
                return False
            if self._current_process is not None and self._current_process.poll() is None:
                return True
            if self._playback_thread is not None and self._playback_thread.is_alive():
                return True
            return False

    def stop_audio(self) -> bool:
        """Emergency Stop: Instantly kill any active playback process and cancel retries."""
        with self._lock:
            logger.info("[AUDIO] Playback stopped immediately (Emergency Stop)")
            return self._stop_current_process_locked()

    def _stop_current_process_locked(self) -> bool:
        """Internal helper to terminate the current playback process while holding self._lock."""
        self._stop_event.set()
        ok = True
        if self._current_process is not None:
            try:
                if self._current_process.poll() is None:
                    self._current_process.terminate()
                    try:
                        self._current_process.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        self._current_process.kill()
                        try:
                            self._current_process.wait(timeout=0.5)
                        except Exception:
                            pass
                self._current_process = None
            except Exception as e:
                logger.error(f"Error terminating playback process: {e}")
                self._current_process = None
                ok = False

        # Defense-in-depth: also purge OS-level active playback so no orphaned player survives Emergency Stop
        if config.SIMULATION:
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        else:
            try:
                subprocess.run(
                    ["pkill", "-9", "-x", "aplay"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.0,
                    check=False,
                )
            except Exception:
                pass
        return ok

_audio_driver_instance: AudioDriver | None = None

def get_audio_driver() -> AudioDriver:
    """Return the global AudioDriver singleton."""
    global _audio_driver_instance
    if _audio_driver_instance is None:
        _audio_driver_instance = AudioDriver()
    return _audio_driver_instance
