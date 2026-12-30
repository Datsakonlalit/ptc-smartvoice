"""Orange Pi PC Plus GPIO Relay Controller & Safety Watchdog HAL.

Handles physical relay switching via Active-High GPIO PA6 (Physical Pin 7).
Supports:
- Linux: gpiod (v1/v2) with CLI fallback (gpiofind, gpioset, gpioget).
- Windows: In-memory hardware simulation with audit-trail logging.
- 5-Layer Safeguard #4: Background Safety Watchdog auto-cutting power if ON > 600s.
"""

from datetime import datetime
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any

from app.core import config
from app.db.database import log_audit, set_system_state

logger = logging.getLogger("OrangePiPA.GPIO")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s")

class GPIORelayController:
    """Cross-platform Active-High GPIO Relay Controller with Safety Watchdog."""

    def __init__(
        self,
        chip_name: str = config.GPIO_CHIP,
        line_offset: int = config.GPIO_LINE_OFFSET,
        pin_name: str = config.GPIO_PIN_NAME,
        max_on_seconds: float = config.MAX_RELAY_ON_SECONDS,
        watchdog_interval: float = 5.0,
        enable_watchdog: bool = True,
        db_path: Path | str | None = None,
    ) -> None:
        self.chip_name = chip_name
        self.line_offset = line_offset
        self.pin_name = pin_name
        profile = config.GPIO_PROFILES.get(pin_name, {})
        self.physical_pin = int(profile.get("physical_pin", config.GPIO_PHYSICAL_PIN))
        self.max_on_seconds = max_on_seconds
        self.watchdog_interval = watchdog_interval
        self.db_path = db_path

        self._lock = threading.Lock()
        self._turned_on_timestamp: float | None = None
        self._hard_on_since: float | None = None
        self.hard_max_on_seconds = float(max_on_seconds) * 3.0
        self._is_active = False
        self._pa_active: bool = False
        self._lighting_active: bool = False
        self.watchdog_triggered = threading.Event()

        self._auto_off_timer: threading.Timer | None = None
        self._auto_off_deadline: float | None = None

        self._gpiod_chip: Any = None
        self._gpiod_line: Any = None
        self._gpiod_request: Any = None
        self._gpiod_version: int = 0
        self._use_sysfs: bool = False
        self._use_gpio_ctrl: bool = False
        self._sysfs_pin_num: int = int(line_offset)

        self._sim_state = 0

        if not config.SIMULATION:
            self._init_linux_hardware()
        else:
            logger.info(f"Initializing GPIO Relay ({self.pin_name} Pin {self.physical_pin}) in SIMULATION mode (Windows)")
            self._sim_state = 0

        self.turn_off()

        self._watchdog_running = False
        self._watchdog_thread: threading.Thread | None = None
        if enable_watchdog:
            self.start_watchdog()

    def _init_linux_hardware(self) -> None:
        """Discover active GPIO pin and initialize gpio-ctrl / gpiod / sysfs on Linux."""
        self._use_gpio_ctrl = False
        self._gpiod_version = 0
        self._use_sysfs = False
        self._sysfs_pin_num = int(self.line_offset)

        gpio_ctrl_bin = Path("/usr/local/bin/gpio-ctrl")
        if self.pin_name in config.GPIO_PROFILES and gpio_ctrl_bin.exists():
            probe = self._run_gpio_ctrl(self.pin_name, "status")
            if probe.get("ok"):
                self._use_gpio_ctrl = True
                logger.info(f"Using /usr/local/bin/gpio-ctrl for {self.pin_name} (Pin {self.physical_pin}) relay control")
                return
            logger.warning(f"gpio-ctrl unavailable ({probe.get('error')}); falling back to gpiod/sysfs")

        if shutil.which("gpiofind"):
            try:
                res = subprocess.run(
                    ["gpiofind", self.pin_name],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5,
                )
                if res.returncode == 0 and res.stdout.strip():
                    parts = res.stdout.strip().split()
                    if len(parts) >= 2:
                        self.chip_name = parts[0]
                        self.line_offset = int(parts[1])
                        logger.info(f"Auto-discovered {self.pin_name} -> {self.chip_name} line {self.line_offset}")
            except Exception as e:
                logger.warning(f"Failed to run gpiofind: {e}. Falling back to default: {self.chip_name} line {self.line_offset}")

        try:
            import gpiod

            if hasattr(gpiod, "request_lines"):
                self._gpiod_version = 2
                logger.info("Using native gpiod v2 for GPIO control")
            elif hasattr(gpiod, "Chip"):
                self._gpiod_version = 1
                chip_dev = self.chip_name if self.chip_name.startswith("/dev/") else f"/dev/{self.chip_name}"
                self._gpiod_chip = gpiod.Chip(chip_dev)
                self._gpiod_line = self._gpiod_chip.get_line(self.line_offset)
                self._gpiod_line.request(
                    consumer="orangepi-pa",
                    type=gpiod.LINE_REQ_DIR_OUT,
                    default_vals=[0],
                )
                logger.info(f"Using native gpiod v1 for GPIO control ({self.chip_name} line {self.line_offset})")
        except ImportError:
            self._gpiod_version = 0
            logger.info("gpiod Python module not installed. Checking sysfs/CLI fallback")
        except Exception as e:
            self._gpiod_version = 0
            logger.warning(f"Error initializing gpiod: {e}. Checking sysfs/CLI fallback")

        if self._gpiod_version == 0 and not shutil.which("gpioset"):
            sysfs_base = Path("/sys/class/gpio")
            if sysfs_base.exists():
                try:
                    gpio_dir = sysfs_base / f"gpio{self._sysfs_pin_num}"
                    if not gpio_dir.exists():
                        (sysfs_base / "export").write_text(str(self._sysfs_pin_num))
                    (gpio_dir / "direction").write_text("out")
                    self._use_sysfs = True
                    logger.info(f"Using Linux sysfs /sys/class/gpio/gpio{self._sysfs_pin_num} for GPIO PA6 control")
                except Exception as e:
                    logger.warning(f"Failed to initialize sysfs gpio{self._sysfs_pin_num}: {e}")

    def _turn_on_hardware_locked(self) -> bool:
        """Ensure hardware relay is ON and update system state (caller must hold self._lock)."""
        success = self._set_gpio_state(1)
        if success:
            if not self._is_active or self._turned_on_timestamp is None:
                now_m = time.monotonic()
                self._turned_on_timestamp = now_m
                self._hard_on_since = now_m
            self._is_active = True
            self.watchdog_triggered.clear()
            set_system_state("relay_state", "ON", db_path=self.db_path)
            set_system_state("relay_last_on_time", datetime.now().isoformat(), db_path=self.db_path)
        return success

    def _turn_off_hardware_locked(self) -> bool:
        """Cut hardware relay OFF and update system state (caller must hold self._lock)."""
        success = self._set_gpio_state(0)
        if success:
            self._is_active = False
            self._turned_on_timestamp = None
            self._hard_on_since = None
            set_system_state("relay_state", "OFF", db_path=self.db_path)
            set_system_state("relay_last_off_time", datetime.now().isoformat(), db_path=self.db_path)
        return success

    def turn_on(self) -> bool:
        """Switch Relay to ON (Active-High: Logic 1 / 3.3V) and mark PA owner active."""
        with self._lock:
            self._pa_active = True
            success = self._turn_on_hardware_locked()
            if success:
                logger.info(f"[RELAY] GPIO {self.pin_name} (Pin {self.physical_pin}) -> ON (1) [Power Supplied]")
            return success

    def turn_off(self) -> bool:
        """Release PA owner; cut hardware relay OFF only if lighting owner is inactive."""
        with self._lock:
            self._pa_active = False
            if self._lighting_active:
                logger.info(
                    f"[RELAY] PA released, keeping GPIO {self.pin_name} (Pin {self.physical_pin}) ON "
                    f"(lighting_active=True)"
                )
                return True
            self._cancel_auto_off_timer_locked()
            success = self._turn_off_hardware_locked()
            if success:
                logger.info(f"[RELAY] GPIO {self.pin_name} (Pin {self.physical_pin}) -> OFF (0) [Power Cut]")
            return success

    def force_off(self) -> bool:
        """Clear BOTH PA and lighting owners and cut hardware relay OFF immediately."""
        with self._lock:
            self._cancel_auto_off_timer_locked()
            self._pa_active = False
            self._lighting_active = False
            success = self._turn_off_hardware_locked()
            if success:
                logger.info(f"[RELAY] GPIO {self.pin_name} (Pin {self.physical_pin}) -> FORCE OFF (0) [Power Cut]")
            return success

    def get_owner_state(self, *, ok: bool = True, blocked_by_pa: bool = False) -> dict[str, Any]:
        """Return current Dual-Owner Reference Arbiter state."""
        with self._lock:
            pa_active = self._pa_active
            lighting_active = self._lighting_active
            pin = self.pin_name
            physical_pin = self.physical_pin
        return {
            "ok": ok,
            "pa_active": pa_active,
            "lighting_active": lighting_active,
            "relay_on": self.is_on(),
            "blocked_by_pa": blocked_by_pa,
            "pin": pin,
            "physical_pin": physical_pin,
        }

    def set_pa_active(self, active: bool) -> dict[str, Any]:
        """Set PA owner state and update relay hardware via arbiter."""
        ok = self.turn_on() if active else self.turn_off()
        return self.get_owner_state(ok=ok)

    def set_lighting_active(self, active: bool) -> dict[str, Any]:
        """Set Lighting owner state and update relay hardware via arbiter."""
        if active:
            with self._lock:
                self._lighting_active = True
                success = self._turn_on_hardware_locked()
                if success:
                    logger.info(f"[RELAY] Lighting ON -> GPIO {self.pin_name} (Pin {self.physical_pin}) ON")
            return self.get_owner_state(ok=success, blocked_by_pa=False)

        with self._lock:
            self._lighting_active = False
            if self._pa_active:
                logger.info(
                    f"[RELAY] Lighting OFF blocked by PA active on GPIO {self.pin_name} (Pin {self.physical_pin})"
                )
                blocked = True
                success = True
            else:
                self._cancel_auto_off_timer_locked()
                blocked = False
                success = self._turn_off_hardware_locked()
                if success:
                    logger.info(f"[RELAY] Lighting OFF -> GPIO {self.pin_name} (Pin {self.physical_pin}) OFF")
        return self.get_owner_state(ok=success, blocked_by_pa=blocked)

    def _run_gpio_ctrl(self, *args: str) -> dict[str, Any]:
        """Execute /usr/local/bin/gpio-ctrl via sudo -n and parse JSON output."""
        cmd = ["sudo", "-n", "/usr/local/bin/gpio-ctrl", *args]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
            if res.returncode != 0:
                return {"ok": False, "error": (res.stderr or res.stdout or f"exit {res.returncode}").strip()}
            return self._parse_gpio_ctrl_json(res.stdout)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _parse_gpio_ctrl_json(self, raw_json: str) -> dict[str, Any]:
        """Parse JSON output from /usr/local/bin/gpio-ctrl."""
        import json
        try:
            data = json.loads((raw_json or "").strip())
            pin_block = data.get("output") or data.get(self.pin_name.lower()) or data.get("pa20") or {}
            pa12 = data.get("pa12") or {}
            val = int(pin_block.get("value", 1 if data.get("output_on") else 0))
            return {
                "ok": True,
                "pin": self.pin_name,
                "physical_pin": int(pin_block.get("physical_pin", self.physical_pin)),
                "mode": str(pin_block.get("mode", "OUT")),
                "value": val,
                "state": str(pin_block.get("state", "ON" if val == 1 else "OFF")),
                "driver": "gpio-ctrl",
                "pa12_pressed": bool(pa12.get("pressed", False)),
            }
        except Exception as e:
            return {"ok": False, "error": f"Invalid gpio-ctrl JSON: {e}"}

    def set_pin_profile(self, pin_name: str) -> dict[str, Any]:
        """Switch active relay GPIO profile (PA20 or PA6), turning off previous pin first."""
        norm = str(pin_name or "PA20").strip().upper()
        if norm not in config.GPIO_PROFILES:
            norm = "PA20"
        profile = config.GPIO_PROFILES[norm]
        if norm != self.pin_name:
            self.force_off()
            with self._lock:
                if self._gpiod_line and hasattr(self._gpiod_line, "release"):
                    try:
                        self._gpiod_line.release()
                    except Exception:
                        pass
                    self._gpiod_line = None
                self.pin_name = profile["pin_name"]
                self.physical_pin = int(profile["physical_pin"])
                self.line_offset = int(profile["line_offset"])
                self._sysfs_pin_num = int(profile["line_offset"])
                if not config.SIMULATION:
                    self._init_linux_hardware()
        return dict(profile)

    def readback_status(self) -> dict[str, Any]:
        """Return verified hardware readback status (never fabricates success on Linux)."""
        if not config.SIMULATION and self._use_gpio_ctrl:
            res = self._run_gpio_ctrl(self.pin_name, "status")
            if res.get("ok"):
                return res
            return {
                "ok": False,
                "pin": self.pin_name,
                "physical_pin": self.physical_pin,
                "mode": "ERR",
                "value": -1,
                "state": "ERROR",
                "driver": "gpio-ctrl",
                "pa12_pressed": False,
                "error": res.get("error", "gpio-ctrl error"),
            }
        val, verified, driver = self._read_back_verified()
        if not verified:
            return {
                "ok": False,
                "pin": self.pin_name,
                "physical_pin": self.physical_pin,
                "mode": "ERR",
                "value": -1,
                "state": "ERROR",
                "driver": driver,
                "pa12_pressed": False,
                "error": "ไม่พบไดรเวอร์ GPIO ที่อ่านสถานะจริงได้",
            }
        return {
            "ok": True,
            "pin": self.pin_name,
            "physical_pin": self.physical_pin,
            "mode": "OUT",
            "value": int(val),
            "state": "ON" if int(val) == 1 else "OFF",
            "driver": driver,
            "pa12_pressed": False,
        }

    def _cancel_auto_off_timer_locked(self) -> None:
        if self._auto_off_timer is not None:
            try:
                self._auto_off_timer.cancel()
            except Exception:
                pass
            self._auto_off_timer = None
        self._auto_off_deadline = None

    def start_auto_off_timer(self, seconds: int) -> None:
        """Start or reset countdown timer to automatically turn OFF the relay (thread-safe)."""
        with self._lock:
            self._cancel_auto_off_timer_locked()
            if seconds <= 0:
                return
            self._auto_off_deadline = time.time() + float(seconds)
            t = threading.Timer(float(seconds), self.turn_off)
            t.daemon = True
            self._auto_off_timer = t
            t.start()

    def cancel_auto_off_timer(self) -> None:
        """Cancel active auto-off countdown timer if running (thread-safe)."""
        with self._lock:
            self._cancel_auto_off_timer_locked()

    def get_auto_off_remaining(self) -> int:
        """Return remaining seconds until auto-off, or 0 if no timer active."""
        with self._lock:
            deadline = self._auto_off_deadline
        if not deadline:
            return 0
        rem = int(round(deadline - time.time()))
        if rem <= 0:
            return 0
        return rem

    def _set_gpio_state(self, val: int) -> bool:
        """Internal low-level hardware or simulated GPIO state switch."""
        if config.SIMULATION:
            self._sim_state = 1 if val else 0
            return True

        try:
            if self._use_gpio_ctrl:
                res = self._run_gpio_ctrl(self.pin_name, "on" if val else "off")
                if res.get("ok"):
                    self._sim_state = 1 if val else 0
                    return True
                logger.warning(f"gpio-ctrl failed ({res.get('error')}); trying fallback")
            if self._gpiod_version == 1 and self._gpiod_line:
                self._gpiod_line.set_value(val)
                return True
            elif self._gpiod_version == 2:
                import gpiod
                if self._gpiod_request is None:
                    chip_dev = self.chip_name if self.chip_name.startswith("/dev/") else f"/dev/{self.chip_name}"
                    line_cfg = {self.line_offset: gpiod.LineSettings(direction=gpiod.line.Direction.OUTPUT, output_value=gpiod.line.Value(val))}
                    self._gpiod_request = gpiod.request_lines(chip_dev, consumer="orangepi-pa", config=line_cfg)
                self._gpiod_request.set_value(self.line_offset, gpiod.line.Value(val))
                return True
            elif self._use_sysfs:
                val_path = Path(f"/sys/class/gpio/gpio{self._sysfs_pin_num}/value")
                val_path.write_text(str(1 if val else 0))
                self._sim_state = 1 if val else 0
                return True
            elif shutil.which("gpioset"):
                chip_dev = self.chip_name if not self.chip_name.startswith("/dev/") else Path(self.chip_name).name
                cmd = ["gpioset", "-m", "exit", chip_dev, f"{self.line_offset}={val}"]
                res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
                return res.returncode == 0
            else:
                logger.error(f"No GPIO hardware driver available on Linux for {self.pin_name}; refusing to fake success")
                return False
        except Exception as e:
            logger.error(f"Error setting GPIO {self.pin_name} to {val}: {e}")
            return False

    def _read_back_verified(self) -> tuple[int, bool, str]:
        """Read back actual hardware pin state and return (value, verified, driver_name)."""
        if config.SIMULATION:
            return self._sim_state, True, "simulation"

        try:
            if self._use_gpio_ctrl:
                res = self._run_gpio_ctrl(self.pin_name, "status")
                if res.get("ok"):
                    return int(res.get("value", 0)), True, "gpio-ctrl"
            if self._gpiod_version == 1 and self._gpiod_line:
                return int(self._gpiod_line.get_value()), True, "gpiod-v1"
            if self._gpiod_version == 2:
                import gpiod
                with self._lock:
                    req = self._gpiod_request
                    if req is not None:
                        v = req.get_value(self.line_offset)
                        return (1 if v == gpiod.line.Value.ACTIVE else 0), True, "gpiod-v2"
                chip_dev = self.chip_name if self.chip_name.startswith("/dev/") else f"/dev/{self.chip_name}"
                line_cfg = {self.line_offset: gpiod.LineSettings(direction=gpiod.line.Direction.AS_IS)}
                with gpiod.request_lines(chip_dev, consumer="orangepi-pa-read", config=line_cfg) as req:
                    v = req.get_value(self.line_offset)
                    return (1 if v == gpiod.line.Value.ACTIVE else 0), True, "gpiod-v2"
            if self._use_sysfs:
                val_path = Path(f"/sys/class/gpio/gpio{self._sysfs_pin_num}/value")
                if val_path.exists():
                    return int(val_path.read_text().strip() or "0"), True, "sysfs"
            if shutil.which("gpioget"):
                chip_dev = self.chip_name if not self.chip_name.startswith("/dev/") else Path(self.chip_name).name
                res = subprocess.run(["gpioget", chip_dev, str(self.line_offset)], capture_output=True, text=True, check=False, timeout=5)
                if res.returncode == 0 and res.stdout.strip():
                    return int(res.stdout.strip().split()[0]), True, "gpioget"
        except Exception as e:
            logger.error(f"Error reading back GPIO {self.pin_name}: {e}")
        return 0, False, "none"

    def read_back(self) -> int:
        """Read back actual physical hardware logic state (0 or 1)."""
        val, verified, _ = self._read_back_verified()
        return val if verified else 0

    def is_on_fast(self) -> bool:
        """Non-blocking cached relay state for high-frequency telemetry (zero subprocess overhead)."""
        with self._lock:
            return bool(self._is_active)

    def is_on(self) -> bool:
        """Check if relay is currently commanded ON and verified."""
        return self.read_back() == 1

    def get_on_duration(self) -> float:
        """Return the number of seconds the relay has been continuously ON (monotonic, immune to NTP steps)."""
        with self._lock:
            if self._is_active and self._turned_on_timestamp is not None:
                return max(0.0, time.monotonic() - self._turned_on_timestamp)
            return 0.0

    def start_watchdog(self) -> None:
        """Start Background Safety Watchdog thread."""
        if self._watchdog_running:
            return
        self._watchdog_running = True
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="RelaySafetyWatchdog",
            daemon=True,
        )
        self._watchdog_thread.start()
        logger.info(f"Relay Safety Watchdog started (Max ON: {self.max_on_seconds}s, Check: {self.watchdog_interval}s)")

    def stop_watchdog(self) -> None:
        """Stop Safety Watchdog thread."""
        self._watchdog_running = False
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=2.0)

    def _is_audio_playing(self) -> bool:
        """Return True if local ALSA audio playback is currently active."""
        try:
            from app.audio import audio_driver
            return bool(audio_driver.get_audio_driver().is_playing())
        except Exception:
            return False

    def _watchdog_loop(self) -> None:
        """Watchdog loop checking relay continuous ON duration (pauses while audio is playing)."""
        while self._watchdog_running:
            time.sleep(self.watchdog_interval)
            try:
                if self.is_on():
                    with self._lock:
                        hard_elapsed = (
                            (time.monotonic() - self._hard_on_since)
                            if self._hard_on_since is not None
                            else 0.0
                        )
                    if self._is_audio_playing() and hard_elapsed < self.hard_max_on_seconds:
                        with self._lock:
                            self._turned_on_timestamp = time.monotonic()
                        continue
                    elapsed = max(self.get_on_duration(), hard_elapsed) if hard_elapsed >= self.hard_max_on_seconds else self.get_on_duration()
                    if elapsed >= self.max_on_seconds or hard_elapsed >= self.hard_max_on_seconds:
                        logger.critical(
                            f"[SAFETY WATCHDOG] Relay ON duration ({elapsed:.1f}s) exceeded limit ({self.max_on_seconds}s)! "
                            f"Performing EMERGENCY AUTO-CUT to protect amplifier."
                        )
                        log_audit(
                            actor="SAFETY_WATCHDOG",
                            action="AUTO_CUT_TIMEOUT",
                            target=f"GPIO_{self.pin_name}",
                            status="EMERGENCY_SHUTDOWN",
                            details=(
                                f"Relay was ON for {elapsed:.1f}s exceeding maximum safe limit of "
                                f"{self.max_on_seconds}s. Forcefully switched to LOW (0)."
                            ),
                            db_path=self.db_path,
                        )
                        self.force_off()
                        self.watchdog_triggered.set()
            except Exception as e:
                logger.error(f"Exception inside Safety Watchdog loop: {e}")

    def cleanup(self) -> None:
        """Clean up resources, turn off relay, and stop watchdog."""
        self.stop_watchdog()
        self.force_off()
        with self._lock:
            req = self._gpiod_request
            self._gpiod_request = None
            if req is not None and hasattr(req, "release"):
                try:
                    req.release()
                except Exception:
                    pass
        if self._gpiod_line and hasattr(self._gpiod_line, "release"):
            try:
                self._gpiod_line.release()
            except Exception:
                pass

_relay_instance: GPIORelayController | None = None

def get_relay() -> GPIORelayController:
    """Return the global GPIORelayController singleton."""
    global _relay_instance
    if _relay_instance is None:
        _relay_instance = GPIORelayController()
    return _relay_instance
