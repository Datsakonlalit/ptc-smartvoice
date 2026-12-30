"""Orange Pi PC Plus Hardware RTC (DS3231 Precision Clock) HAL.

Handles:
- Linux: Reading DS3231 via /dev/rtc0 (I2C0: TWI0-SDA Pin 3, TWI0-SCL Pin 5).
  Checking drift between RTC and system clock, syncing via hwclock.
- Windows: Simulated precision clock matching local system time.
"""

from datetime import datetime, timedelta
import logging
from pathlib import Path
import subprocess
import time
from typing import Any
import urllib.request

from app.core import config

logger = logging.getLogger("OrangePiPA.RTC")

_RTC_CACHE_TTL_SEC: float = 60.0
_rtc_cache_mono: float = 0.0
_rtc_cache_dt: datetime | None = None
_rtc_cache_status: str | None = None
_rtc_cache_details: str = ""


# /run is emptied at power-off, so this mark never outlives the clock it vouches for
_CLOCK_MARK = Path("/run/ptc-clock-ok")
_NTP_MARK = Path("/run/systemd/timesync/synchronized")
_clock_trusted: bool = False


def mark_clock_trusted() -> None:
    global _clock_trusted
    _clock_trusted = True
    try:
        _CLOCK_MARK.touch()
    except OSError:
        pass


def clock_is_trusted() -> bool:
    """False after a power cut until the time is confirmed. This board has no clock of its own without a DS3231."""
    if config.SIMULATION or _clock_trusted:
        return True
    if _CLOCK_MARK.exists() or _NTP_MARK.exists():
        mark_clock_trusted()
        return True
    info = get_rtc_info()
    if info["status"] == "HARDWARE_OK" and str(info["rtc_time"]) >= "2026":
        if info["is_valid"] or sync_system_from_rtc():
            mark_clock_trusted()
            return True
    return False


def clear_rtc_cache() -> None:
    """Invalidate cached RTC hardware reading so next call queries hwclock."""
    global _rtc_cache_mono, _rtc_cache_dt, _rtc_cache_status, _rtc_cache_details
    _rtc_cache_mono = 0.0
    _rtc_cache_dt = None
    _rtc_cache_status = None
    _rtc_cache_details = ""

def _run_privileged(cmd: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    """Run privileged Linux command, adding sudo if running as non-root user."""
    import os
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)

def get_rtc_info() -> dict[str, Any]:
    """Retrieve system time, RTC hardware clock time, and calculate drift.

    Returns:
        dict containing system_time, rtc_time, diff_seconds, status, and is_valid.
    """
    now_sys = datetime.now()

    if config.SIMULATION:
        return {
            "system_time": now_sys.isoformat(),
            "rtc_time": now_sys.isoformat(),
            "diff_seconds": 0.0,
            "status": "SIMULATED_OK",
            "is_valid": True,
            "details": "Windows simulated DS3231 Precision RTC",
        }

    rtc_device = Path("/dev/rtc0")
    if not rtc_device.exists():
        return {
            "system_time": now_sys.isoformat(),
            "rtc_time": None,
            "diff_seconds": 0.0,
            "status": "DEVICE_NOT_FOUND",
            "is_valid": False,
            "details": "/dev/rtc0 not found. Check DS3231 wiring (Pin 3 SDA, Pin 5 SCL, Pin 1 3.3V)",
        }

    now_mono = time.monotonic()
    if _rtc_cache_status is not None and (now_mono - _rtc_cache_mono) < _RTC_CACHE_TTL_SEC:
        if _rtc_cache_status == "HARDWARE_OK" and _rtc_cache_dt is not None:
            est_rtc = _rtc_cache_dt + timedelta(seconds=(now_mono - _rtc_cache_mono))
            now_naive = now_sys.replace(tzinfo=None)
            drift = (now_naive - est_rtc).total_seconds()
            return {
                "system_time": now_sys.isoformat(),
                "rtc_time": est_rtc.isoformat(),
                "diff_seconds": drift,
                "status": "HARDWARE_OK",
                "is_valid": abs(drift) < 5.0,
                "details": f"DS3231 cached (drift: {drift:.2f}s)",
            }
        return {
            "system_time": now_sys.isoformat(),
            "rtc_time": None,
            "diff_seconds": 0.0,
            "status": _rtc_cache_status,
            "is_valid": False,
            "details": _rtc_cache_details,
        }

    try:
        res = _run_privileged(["hwclock", "-r", "-f", "/dev/rtc0"])
        if res.returncode == 0 and res.stdout.strip():
            rtc_str = res.stdout.strip()
            parts = rtc_str.split()
            rtc_dt = datetime.fromisoformat(f"{parts[0]}T{parts[1]}").replace(tzinfo=None)
            now_naive = now_sys.replace(tzinfo=None)
            drift = (now_naive - rtc_dt).total_seconds()
            _set_rtc_cache(now_mono, rtc_dt, "HARDWARE_OK", f"DS3231 read successfully, drift: {drift:.2f}s")
            return {
                "system_time": now_sys.isoformat(),
                "rtc_time": rtc_dt.isoformat(),
                "diff_seconds": drift,
                "status": "HARDWARE_OK",
                "is_valid": abs(drift) < 5.0,
                "details": f"DS3231 read successfully, drift: {drift:.2f}s",
            }
        else:
            err_detail = f"hwclock error: {res.stderr.strip()}"
            _set_rtc_cache(now_mono, None, "READ_ERROR", err_detail)
            return {
                "system_time": now_sys.isoformat(),
                "rtc_time": None,
                "diff_seconds": 0.0,
                "status": "READ_ERROR",
                "is_valid": False,
                "details": err_detail,
            }
    except Exception as e:
        logger.error(f"Error querying RTC: {e}")
        _set_rtc_cache(now_mono, None, "EXCEPTION", str(e))
        return {
            "system_time": now_sys.isoformat(),
            "rtc_time": None,
            "diff_seconds": 0.0,
            "status": "EXCEPTION",
            "is_valid": False,
            "details": str(e),
        }


def _set_rtc_cache(mono: float, rtc_dt: datetime | None, status: str, details: str) -> None:
    global _rtc_cache_mono, _rtc_cache_dt, _rtc_cache_status, _rtc_cache_details
    _rtc_cache_mono = mono
    _rtc_cache_dt = rtc_dt
    _rtc_cache_status = status
    _rtc_cache_details = details

def sync_system_from_rtc() -> bool:
    """Sync system clock from RTC hardware clock (hwclock -s).

    Used during boot before network NTP is available.
    """
    if config.SIMULATION:
        logger.info("[RTC SIMULATION] Synced system clock from simulated RTC")
        return True

    try:
        res = _run_privileged(["hwclock", "-s", "-f", "/dev/rtc0"])
        if res.returncode == 0:
            clear_rtc_cache()
        return res.returncode == 0
    except Exception as e:
        logger.error(f"Failed to sync system from RTC: {e}")
        return False

def sync_rtc_from_system() -> bool:
    """Write current accurate NTP system clock to RTC hardware clock (hwclock -w)."""
    if config.SIMULATION:
        logger.info("[RTC SIMULATION] Synced simulated RTC from system clock")
        return True

    try:
        res = _run_privileged(["hwclock", "-w", "-f", "/dev/rtc0"])
        if res.returncode == 0:
            clear_rtc_cache()
        return res.returncode == 0
    except Exception as e:
        logger.error(f"Failed to sync RTC from system: {e}")
        return False

def set_system_and_rtc_time(dt: datetime) -> bool:
    """Set Linux system time and write it to DS3231 RTC hardware clock.

    Used when client browser syncs local time to Orange Pi server.
    """
    if config.SIMULATION:
        logger.info(f"[RTC SIMULATION] Set system time to {dt}")
        return True

    try:
        date_str = dt.strftime("%Y-%m-%d %H:%M:%S.%f")
        res = _run_privileged(["date", "-s", date_str])
        if res.returncode != 0:
            date_str = dt.strftime("%Y-%m-%d %H:%M:%S")
            res = _run_privileged(["date", "-s", date_str])
        if res.returncode == 0:
            mark_clock_trusted()
            sync_rtc_from_system()
            logger.info(f"System time updated to {date_str} and written to RTC")
            return True
        else:
            logger.error(f"Failed to set date: {res.stderr.strip()}")
            return False
    except Exception as e:
        logger.error(f"Exception setting system time: {e}")
        return False


def _fetch_sntp_utc(timeout: float = 2.0) -> tuple[datetime, str] | None:
    """Query World Standard Time via SNTP (UDP 123) with millisecond precision & RTT/2 compensation."""
    import socket
    import struct
    import time as _time
    from datetime import timezone

    ntp_delta = 2208988800  # 1900 -> 1970 epoch offset
    servers = ("time.google.com", "time.cloudflare.com", "th.pool.ntp.org", "pool.ntp.org")
    packet = b"\x1b" + 47 * b"\0"

    for host in servers:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        try:
            t0 = _time.monotonic()
            sock.sendto(packet, (host, 123))
            data, _ = sock.recvfrom(1024)
            t1 = _time.monotonic()
            if len(data) >= 48:
                tx_sec, tx_frac = struct.unpack("!II", data[40:48])
                unix_ts = (tx_sec - ntp_delta) + (tx_frac / 4294967296.0) + ((t1 - t0) / 2.0)
                return datetime.fromtimestamp(unix_ts, tz=timezone.utc), f"sntp://{host}"
        except Exception as e:
            logger.debug(f"SNTP attempt failed for {host}: {e}")
        finally:
            sock.close()
    return None


def sync_time_from_http() -> tuple[bool, str]:
    """Fetch high-precision World Standard Time (SNTP primary, RTT-compensated HTTPS fallback) and set system & RTC."""
    if config.SIMULATION:
        logger.info("[RTC SIMULATION] HTTP time sync simulated")
        return True, datetime.now().isoformat()

    import time as _time
    from datetime import timezone, timedelta

    thai_tz = timezone(timedelta(hours=7))

    # Tier 1: Sub-second SNTP (millisecond precision)
    sntp_res = _fetch_sntp_utc(timeout=2.0)
    if sntp_res is not None:
        dt_utc, src = sntp_res
        dt_thai = dt_utc.astimezone(thai_tz).replace(tzinfo=None)
        if set_system_and_rtc_time(dt_thai):
            logger.info(f"Synchronized World Time via {src}: {dt_thai}")
            return True, dt_thai.isoformat()

    # Tier 2: HTTPS Date header fallback with RTT/2 + 0.5s truncation midpoint compensation (stdlib urllib, zero external deps)
    from email.utils import parsedate_to_datetime

    endpoints = [
        "https://www.google.com",
        "https://www.cloudflare.com",
        "https://speech.platform.bing.com",
    ]
    for url in endpoints:
        try:
            t0 = _time.monotonic()
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "PTC-SmartVoice/3.2"})
            with urllib.request.urlopen(req, timeout=3.0) as r:
                rtt = _time.monotonic() - t0
                d_str = r.headers.get("Date")
            if d_str:
                dt_utc = parsedate_to_datetime(d_str) + timedelta(seconds=(rtt / 2.0) + 0.5)
                dt_thai = dt_utc.astimezone(thai_tz).replace(tzinfo=None)
                if set_system_and_rtc_time(dt_thai):
                    logger.info(f"Synchronized time via HTTP Date header from {url} (rtt={rtt:.2f}s): {dt_thai}")
                    return True, dt_thai.isoformat()
        except Exception as e:
            logger.warning(f"HTTP time sync attempt failed for {url}: {e}")
    return False, ""

