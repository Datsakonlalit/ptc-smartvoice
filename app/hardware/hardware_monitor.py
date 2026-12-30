"""Hardware Monitor & Diagnostic Module for Orange Pi Auto-PA (PTC SmartVoice).

Provides real Linux sysfs / ALSA audio device inspection, optional PA7 contact sensing,
and comprehensive Windows simulation for automated testing and CI.
"""

from __future__ import annotations

import logging
import math
import os
import platform
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

from app.core import config
from app.hardware import gpio_relay

logger = logging.getLogger("OrangePiPA.HardwareMonitor")

_hardware_monitor_instance: HardwareMonitor | None = None


def read_memory(source: Path = Path("/proc/meminfo")) -> dict[str, int] | None:
    """Free and total memory in MB, or None where the system does not tell (Windows)."""
    try:
        rows = (line.split() for line in source.read_text().splitlines())
        kb = {row[0].rstrip(":"): int(row[1]) for row in rows if len(row) >= 2 and row[1].isdigit()}
        # Kernels before 3.14 do not give MemAvailable
        available = kb.get("MemAvailable", kb["MemFree"] + kb.get("Buffers", 0) + kb.get("Cached", 0))
        return {
            "available_mb": available // 1024,
            "total_mb": kb["MemTotal"] // 1024,
            "swap_free_mb": kb.get("SwapFree", 0) // 1024,
            "swap_total_mb": kb.get("SwapTotal", 0) // 1024,
        }
    except (OSError, KeyError):
        return None


class HardwareMonitor:
    """Monitors PA6 Relay, PA7 Amp Power Contact, ALSA card0, and 3.5mm Speaker Jack."""

    CACHE_TTL_SEC: float = 5.0

    def __init__(self) -> None:
        self.is_linux = platform.system() == "Linux"
        self.simulation = config.SIMULATION or not self.is_linux

        self._sim_jack_connected: bool = True
        self._sim_relay_stuck: bool = False
        self._sim_pa7_value: int | None = None
        self._sim_soundcard_ready: bool = True
        self._sim_ffmpeg_available: bool = True

        self._jack_cache: dict[str, Any] | None = None
        self._jack_cache_time: float = 0.0
        self._soundcard_cache: dict[str, Any] | None = None
        self._soundcard_cache_time: float = 0.0

    def clear_cache(self) -> None:
        """Clear cached telemetry states to force immediate fresh hardware reads."""
        self._jack_cache = None
        self._jack_cache_time = 0.0
        self._soundcard_cache = None
        self._soundcard_cache_time = 0.0

    def reset_simulation(self) -> None:
        """Reset simulation states to healthy defaults."""
        self._sim_jack_connected = True
        self._sim_relay_stuck = False
        self._sim_pa7_value = None
        self._sim_soundcard_ready = True
        self._sim_ffmpeg_available = True
        self.clear_cache()

    def set_simulated_state(
        self,
        jack_connected: bool | None = None,
        relay_stuck: bool | None = None,
        pa7_value: int | None = -999,  # sentinel to differentiate None from unset
        soundcard_ready: bool | None = None,
        ffmpeg_available: bool | None = None,
    ) -> None:
        """Configure simulation overrides for fault testing."""
        if jack_connected is not None:
            self._sim_jack_connected = jack_connected
        if relay_stuck is not None:
            self._sim_relay_stuck = relay_stuck
        if pa7_value != -999:
            self._sim_pa7_value = pa7_value
        if soundcard_ready is not None:
            self._sim_soundcard_ready = soundcard_ready
        if ffmpeg_available is not None:
            self._sim_ffmpeg_available = ffmpeg_available
        self.clear_cache()

    def get_relay_status(self, force_refresh: bool = False) -> dict[str, Any]:
        """Check active relay commanding state vs physical readback state."""
        relay = gpio_relay.get_relay()
        expected_on = bool(getattr(relay, "_is_active", relay.is_on()))
        expected_str = "ON" if expected_on else "OFF"

        if self.simulation and self._sim_relay_stuck:
            actual_on = not expected_on
            rb = {
                "ok": True,
                "pin": getattr(relay, "pin_name", config.GPIO_PIN_NAME),
                "physical_pin": getattr(relay, "physical_pin", config.GPIO_PHYSICAL_PIN),
                "mode": "OUT",
                "value": 1 if actual_on else 0,
                "state": "ON" if actual_on else "OFF",
                "driver": "simulation",
                "pa12_pressed": False,
            }
        else:
            rb = relay.readback_status()
            actual_on = bool(rb.get("ok", False)) and int(rb.get("value", 0)) == 1

        rb_ok = bool(rb.get("ok", True))
        actual_str = ("ON" if actual_on else "OFF") if rb_ok else "ERR"
        match = rb_ok and (expected_on == actual_on)

        return {
            "expected": expected_str,
            "actual": actual_str,
            "match": match,
            "pin": rb.get("pin", getattr(relay, "pin_name", config.GPIO_PIN_NAME)),
            "physical_pin": rb.get("physical_pin", getattr(relay, "physical_pin", config.GPIO_PHYSICAL_PIN)),
            "mode": rb.get("mode", "OUT"),
            "value": rb.get("value", 1 if actual_on else 0),
            "driver": rb.get("driver", "unknown"),
            "pa12_pressed": bool(rb.get("pa12_pressed", False)),
            "ok": bool(rb.get("ok", True)),
            "auto_off_remaining": relay.get_auto_off_remaining(),
        }

    def get_amp_power_status(self, force_refresh: bool = False) -> dict[str, Any]:
        """Check amplifier power status via optional PA7 auxiliary contact sensor or relay inference."""
        relay = gpio_relay.get_relay()
        expected_on = relay.is_on()

        if self.simulation:
            if self._sim_pa7_value is not None:
                return {
                    "detected": bool(self._sim_pa7_value),
                    "source": "PA7_sensor",
                    "pin": "PA7",
                    "detail": "เซนเซอร์ตรวจจับไฟแอมป์จริง (PA7 Pin 8)",
                }
            pin_name = getattr(relay, "pin_name", config.GPIO_PIN_NAME)
            return {
                "detected": expected_on,
                "source": "relay_inferred",
                "pin": pin_name,
                "detail": f"ประเมินตามสถานะคำสั่งเปิด-ปิดรีเลย์ {pin_name} (ไม่ได้ต่อขา PA7)",
            }

        gpio7_path = Path("/sys/class/gpio/gpio7/value")
        if gpio7_path.exists():
            try:
                val = gpio7_path.read_text().strip()
                detected = val == "1"
                return {
                    "detected": detected,
                    "source": "PA7_sensor",
                    "pin": "PA7",
                    "detail": f"เซนเซอร์ตรวจจับไฟแอมป์จริง (PA7={val})",
                }
            except Exception as e:
                logger.debug(f"Optional PA7 read failed: {e}")

        pin_name = getattr(relay, "pin_name", config.GPIO_PIN_NAME)
        return {
            "detected": expected_on,
            "source": "relay_inferred",
            "pin": pin_name,
            "detail": f"ประเมินตามสถานะคำสั่งเปิด-ปิดรีเลย์ {pin_name} (ขา PA7 ไม่ได้ติดตั้ง)",
        }

    def get_soundcard_status(self, force_refresh: bool = False) -> dict[str, Any]:
        """Check ALSA card0 soundcard accessibility and lock state via direct procfs reads."""
        now = time.time()
        if not force_refresh and self._soundcard_cache is not None and (now - self._soundcard_cache_time) < self.CACHE_TTL_SEC:
            return dict(self._soundcard_cache)

        from app.scheduler import scheduler_engine

        driver = scheduler_engine.get_audio_driver()
        busy = driver.is_playing() if hasattr(driver, "is_playing") else False

        if self.simulation:
            res = {
                "ready": self._sim_soundcard_ready,
                "card": "card0 (Audio Codec Sim)",
                "busy": busy,
                "detail": "การ์ดเสียงพร้อมใช้งาน (โหมดจำลอง)" if self._sim_soundcard_ready else "ไม่พบการ์ดเสียง",
            }
            self._soundcard_cache = res
            self._soundcard_cache_time = now
            return res

        if not self.simulation and bool(config.load_runtime_config().get("dispatch_only", False)):
            res = {
                "ready": True,
                "card": "dispatch-only",
                "busy": busy,
                "detail": "โหมด Dispatch-Only (ส่งเสียงออกบอร์ดลูก ไม่ต้องใช้การ์ดเสียงบนบอร์ดแม่)",
            }
            self._soundcard_cache = res
            self._soundcard_cache_time = now
            return res

        card0_proc = Path("/proc/asound/card0")
        card_ready = card0_proc.exists()

        if not card_ready:
            cards_proc = Path("/proc/asound/cards")
            if cards_proc.exists():
                try:
                    card_ready = " 0 [" in cards_proc.read_text()
                except Exception:
                    card_ready = False

        pcm_sub_status = Path("/proc/asound/card0/pcm0p/sub0/status")
        if pcm_sub_status.exists():
            try:
                status_txt = pcm_sub_status.read_text().strip()
                if "RUNNING" in status_txt or "DRAINING" in status_txt:
                    busy = True
            except Exception:
                pass

        if not card_ready and force_refresh:
            try:
                sub = subprocess.run(["aplay", "-l"], capture_output=True, text=True, timeout=2)
                card_ready = sub.returncode == 0 and "card 0" in sub.stdout
            except Exception:
                card_ready = False

        res = {
            "ready": card_ready,
            "card": "card0 (Allwinner H3 Analog Audio Codec)",
            "busy": busy,
            "detail": "การ์ดเสียงพร้อมใช้งาน (ALSA card0)" if card_ready else "ตรวจไม่พบอุปกรณ์เสียง ALSA card0",
        }
        self._soundcard_cache = res
        self._soundcard_cache_time = now
        return res

    def get_speaker_jack_status(self, force_refresh: bool = False) -> dict[str, Any]:
        """Check 3.5mm Headphone / Line Out jack connection state with 5s smart caching."""
        now = time.time()
        if not force_refresh and self._jack_cache is not None and (now - self._jack_cache_time) < self.CACHE_TTL_SEC:
            return dict(self._jack_cache)

        if self.simulation:
            connected = self._sim_jack_connected
            res = {
                "connected": connected,
                "detail": "สายลำโพง 3.5mm เสียบอยู่ปกติ" if connected else "สายลำโพง 3.5mm หลุดหรือไม่พบการเชื่อมต่อ",
            }
            self._jack_cache = res
            self._jack_cache_time = now
            return res

        if bool(config.load_runtime_config().get("dispatch_only", False)):
            res = {
                "connected": True,
                "detail": "โหมด Dispatch-Only (ข้ามการตรวจสายลำโพง 3.5mm บนบอร์ดแม่)",
            }
            self._jack_cache = res
            self._jack_cache_time = now
            return res

        sc = self.get_soundcard_status(force_refresh=force_refresh)
        if not sc.get("ready"):
            res = {
                "connected": False,
                "detail": "ไม่พบการ์ดเสียง ALSA card0 — ไม่สามารถยืนยันสายลำโพงได้",
            }
            self._jack_cache = res
            self._jack_cache_time = now
            return res

        connected = True
        detail = "สายลำโพง 3.5mm เชื่อมต่อปกติ"
        try:
            sub = subprocess.run(
                ["amixer", "-c", "0", "contents"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if sub.returncode == 0:
                stdout_lower = sub.stdout.lower()
                if "headphone jack" in stdout_lower and "values=off" in stdout_lower:
                    connected = False
                    detail = "ตรวจพบแจ็คหูฟัง/ลำโพง 3.5mm หลุด (amixer Jack sense = OFF)"
        except Exception as e:
            logger.debug(f"amixer jack check skipped: {e}")

        res = {
            "connected": connected,
            "detail": detail,
        }
        self._jack_cache = res
        self._jack_cache_time = now
        return res

    def get_status(self, force_refresh: bool = False) -> dict[str, Any]:
        """Generate complete hardware monitoring snapshot."""
        relay = self.get_relay_status(force_refresh=force_refresh)
        amp_power = self.get_amp_power_status(force_refresh=force_refresh)
        soundcard = self.get_soundcard_status(force_refresh=force_refresh)
        speaker_jack = self.get_speaker_jack_status(force_refresh=force_refresh)

        healthy = bool(relay["match"] and soundcard["ready"] and speaker_jack["connected"])

        return {
            "healthy": healthy,
            "relay": relay,
            "amp_power": amp_power,
            "soundcard": soundcard,
            "speaker_jack": speaker_jack,
            "platform": platform.system(),
            "simulation": self.simulation,
        }

    def self_check(self) -> dict[str, Any]:
        """Perform comprehensive 5-point hardware and subsystem diagnostics (forcing fresh uncached reads)."""
        status = self.get_status(force_refresh=True)

        pa6_ok = status["relay"]["match"]
        active_pin = status["relay"].get("pin", config.GPIO_PIN_NAME)
        pa6_check = {
            "status": "OK" if pa6_ok else "ERROR",
            "name": f"รีเลย์จ่ายไฟแอมป์ (GPIO {active_pin})",
            "detail": f"สถานะคำสั่ง: {status['relay']['expected']} | ขาจริง: {status['relay']['actual']}",
        }

        alsa_ok = status["soundcard"]["ready"]
        alsa_check = {
            "status": "OK" if alsa_ok else "ERROR",
            "name": "การ์ดเสียงอนาล็อก (ALSA card0)",
            "detail": status["soundcard"]["detail"],
        }

        jack_ok = status["speaker_jack"]["connected"]
        jack_check = {
            "status": "OK" if jack_ok else "WARNING",
            "name": "สายสัญญาณเสียง 3.5mm (Line Out)",
            "detail": status["speaker_jack"]["detail"],
        }

        ffmpeg_bin = shutil.which("ffmpeg")
        if self.simulation and self._sim_ffmpeg_available and not ffmpeg_bin:
            ffmpeg_ok = True
            ffmpeg_detail = "FFmpeg จำลองพร้อมใช้งาน (Windows Dev Mode)"
        elif ffmpeg_bin:
            ffmpeg_ok = True
            ffmpeg_detail = f"พบโปรแกรม FFmpeg ({ffmpeg_bin})"
        else:
            ffmpeg_ok = False
            ffmpeg_detail = "ไม่พบโปรแกรม FFmpeg ในระบบ (PATH)"

        ffmpeg_check = {
            "status": "OK" if ffmpeg_ok else "ERROR",
            "name": "ตัวแปลงไฟล์เสียง (FFmpeg)",
            "detail": ffmpeg_detail,
        }

        try:
            disk_target = config.AUDIO_CACHE_DIR if config.AUDIO_CACHE_DIR.exists() else Path(".")
            usage = shutil.disk_usage(disk_target)
            free_mb = usage.free / (1024 * 1024)
            free_gb = free_mb / 1024.0
            disk_ok = free_mb > 500
            disk_status = "OK" if free_mb > 1000 else ("WARNING" if disk_ok else "ERROR")
            disk_detail = f"พื้นที่ว่างคงเหลือ {free_gb:.2f} GB (ใช้งาน {usage.used / (1024**3):.2f} GB)"
        except Exception as e:
            disk_status = "WARNING"
            disk_detail = f"ไม่สามารถตรวจสอบพื้นที่ดิสก์ได้: {e}"

        disk_check = {
            "status": disk_status,
            "name": "พื้นที่จัดเก็บข้อมูล (Disk Space)",
            "detail": disk_detail,
        }

        checks = {
            "gpio_pa6": pa6_check,
            "alsa_card": alsa_check,
            "speaker_jack": jack_check,
            "ffmpeg": ffmpeg_check,
            "disk_space": disk_check,
        }

        has_error = any(c["status"] == "ERROR" for c in checks.values())
        has_warning = any(c["status"] == "WARNING" for c in checks.values())
        overall = "ERROR" if has_error else ("WARNING" if has_warning else "OK")

        return {
            "status": overall,
            "checks": checks,
            "healthy": overall == "OK",
        }

    def generate_test_tone_wav(
        self,
        output_path: Path | str,
        frequency: float = 880.0,
        duration: float = 1.5,
        sample_rate: int = 44100,
    ) -> str:
        """Generate a compliant 16-bit 44.1kHz Stereo sine wave audio file with zero external dependencies."""
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)

        n_samples = int(sample_rate * duration)
        amplitude = 32767 * 0.7  # 70% volume to prevent clipping
        two_pi_f = 2.0 * math.pi * frequency

        with wave.open(str(out_p), "wb") as wf:
            wf.setnchannels(2)  # Stereo
            wf.setsampwidth(2)  # 16-bit PCM
            wf.setframerate(sample_rate)

            raw_frames = bytearray()
            for i in range(n_samples):
                t = i / sample_rate
                fade_frames = int(sample_rate * 0.05)
                fade = 1.0
                if i < fade_frames:
                    fade = i / fade_frames
                elif i > n_samples - fade_frames:
                    fade = (n_samples - i) / fade_frames

                val = int(amplitude * fade * math.sin(two_pi_f * t))
                raw_frames.extend(struct.pack("<hh", val, val))

            wf.writeframes(raw_frames)

        logger.info(f"Generated test tone WAV at {out_p} ({frequency}Hz, {duration}s)")
        return str(out_p)

def get_hardware_monitor() -> HardwareMonitor:
    """Return the singleton instance of HardwareMonitor."""
    global _hardware_monitor_instance
    if _hardware_monitor_instance is None:
        _hardware_monitor_instance = HardwareMonitor()
    return _hardware_monitor_instance
