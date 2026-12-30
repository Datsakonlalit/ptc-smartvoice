"""Orange Pi PC Plus Auto-PA (Public Address) System Configuration.

Handles cross-platform paths (Windows Simulation vs. Linux Production)
and defines system-wide constants for GPIO, timing, network, and audio.
"""

from pathlib import Path
import os
import re
import sys
from typing import Any

APP_VERSION = "3.2.0"
LATEST_CHILD_FW_VERSION = "3.2.0"

_SEMVER_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def _parse_semver(version_str: str | None) -> tuple[int, int, int] | None:
    if not version_str or not isinstance(version_str, str):
        return None
    m = _SEMVER_RE.match(version_str.strip())
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    return (major, minor, patch)


def classify_version_status(current: str | None, latest: str = LATEST_CHILD_FW_VERSION) -> str:
    """Classify a board's firmware/app version relative to latest: 'latest', 'outdated', 'ahead', or 'unknown'."""
    cur_t = _parse_semver(current)
    lat_t = _parse_semver(latest)
    if cur_t is None:
        return "unknown"
    if lat_t is None:
        return "latest"
    if cur_t < lat_t:
        return "outdated"
    if cur_t > lat_t:
        return "ahead"
    return "latest"


def is_version_outdated(current: str | None, latest: str = LATEST_CHILD_FW_VERSION) -> bool:
    """Return True if current version is empty/unknown or lower than latest semver."""
    return classify_version_status(current, latest) in ("outdated", "unknown")

IS_WINDOWS = sys.platform.startswith("win")
SIMULATION = IS_WINDOWS

BASE_DIR = Path(__file__).resolve().parent.parent.parent

if SIMULATION:
    LOCAL_DATA_DIR = BASE_DIR / "local_data"
    AUDIO_CACHE_DIR = LOCAL_DATA_DIR / "audio_cache"
    DB_PATH = LOCAL_DATA_DIR / "pa_schedule.db"
    AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
else:
    PRODUCTION_DATA_DIR = Path("/var/lib/orangepi-pa")
    AUDIO_CACHE_DIR = PRODUCTION_DATA_DIR / "audio_cache"
    DB_PATH = PRODUCTION_DATA_DIR / "pa_schedule.db"
    try:
        AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError):
        LOCAL_DATA_DIR = BASE_DIR / "local_data"
        AUDIO_CACHE_DIR = LOCAL_DATA_DIR / "audio_cache"
        DB_PATH = LOCAL_DATA_DIR / "pa_schedule.db"
        AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)

RESERVED_PINS: set[str] = {"PA12", "PA11", "PA7", "PA4", "PA5"}

GPIO_PROFILES: dict[str, dict[str, int | str]] = {
    "PA20": {"pin_name": "PA20", "physical_pin": 37, "line_offset": 20},
    "PA6": {"pin_name": "PA6", "physical_pin": 7, "line_offset": 6},
    "PA13": {"pin_name": "PA13", "physical_pin": 8, "line_offset": 13},
    "PA14": {"pin_name": "PA14", "physical_pin": 10, "line_offset": 14},
    "PA18": {"pin_name": "PA18", "physical_pin": 28, "line_offset": 18},
    "PA19": {"pin_name": "PA19", "physical_pin": 27, "line_offset": 19},
    "PA21": {"pin_name": "PA21", "physical_pin": 26, "line_offset": 21},
    "PA0": {"pin_name": "PA0", "physical_pin": 13, "line_offset": 0},
    "PA1": {"pin_name": "PA1", "physical_pin": 11, "line_offset": 1},
    "PA2": {"pin_name": "PA2", "physical_pin": 22, "line_offset": 2},
    "PA3": {"pin_name": "PA3", "physical_pin": 15, "line_offset": 3},
    "PC0": {"pin_name": "PC0", "physical_pin": 19, "line_offset": 64},
    "PC1": {"pin_name": "PC1", "physical_pin": 21, "line_offset": 65},
    "PC2": {"pin_name": "PC2", "physical_pin": 23, "line_offset": 66},
    "PC3": {"pin_name": "PC3", "physical_pin": 24, "line_offset": 67},
    "PC4": {"pin_name": "PC4", "physical_pin": 16, "line_offset": 68},
    "PC7": {"pin_name": "PC7", "physical_pin": 18, "line_offset": 71},
    "PD14": {"pin_name": "PD14", "physical_pin": 12, "line_offset": 110},
    "PG6": {"pin_name": "PG6", "physical_pin": 38, "line_offset": 198},
    "PG7": {"pin_name": "PG7", "physical_pin": 40, "line_offset": 199},
    "PG8": {"pin_name": "PG8", "physical_pin": 32, "line_offset": 200},
    "PG9": {"pin_name": "PG9", "physical_pin": 36, "line_offset": 201},
}
GPIO_PIN_NAME = "PA20"
GPIO_PHYSICAL_PIN = 37
GPIO_CHIP = "gpiochip0"
GPIO_LINE_OFFSET = 20

PREWARM_SECONDS = 60          # T - 60s: Pre-warming amplifier
DAC_WAKE_SECONDS = 5          # T - 5s: Zero-PCM wake up DAC
COOLDOWN_SECONDS = 60         # Post-playback cooldown (1 minute) before cutting power
RELAY_HOLD_GAP_SECONDS = 300
MAX_RELAY_ON_SECONDS = 600    # Safety timeout: auto-cut power if ON > 10 min
MIN_SCHEDULE_NOTICE_SECONDS = 65  # Minimum lead time to schedule a job

HOST = "0.0.0.0"
PORT = 8000
OPI_WIFI_IP = "192.168.100.254"
OPI_LAN_IP = "10.0.10.254"

VALID_NODE_ROLES: set[str] = {"standalone", "master", "child"}
_DEFAULT_ENV_PATH = BASE_DIR / ".env"
_ENV_UNSET = object()
_DOTENV_CACHE: dict[Path, tuple[int, int, dict[str, str]]] = {}


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    resolved = path.resolve()
    try:
        st = resolved.stat()
    except OSError:
        _DOTENV_CACHE.pop(resolved, None)
        return {}
    if not resolved.is_file():
        _DOTENV_CACHE.pop(resolved, None)
        return {}
    cached = _DOTENV_CACHE.get(resolved)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    values: dict[str, str] = {}
    try:
        raw_lines = resolved.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return {}
    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    _DOTENV_CACHE[resolved] = (st.st_mtime_ns, st.st_size, values)
    return values


def load_runtime_config(env_path: Path | str | None | object = _ENV_UNSET) -> dict[str, Any]:
    file_values: dict[str, str] = {}
    if env_path is _ENV_UNSET:
        file_values = _parse_dotenv_file(BASE_DIR / ".env")
    elif env_path is not None:
        file_values = _parse_dotenv_file(Path(env_path))

    def _get(name: str, default: str = "") -> str:
        if name in os.environ:
            return os.environ[name]
        return file_values.get(name, default)

    raw_role = _get("NODE_ROLE", "standalone").strip().lower()
    node_role = raw_role if raw_role in VALID_NODE_ROLES else "standalone"

    raw_pin = _get("RELAY_GPIO_PIN", "PA20").strip().upper()
    pin_profile = GPIO_PROFILES.get(raw_pin, GPIO_PROFILES["PA20"])

    raw_cache_mb = _get("CHILD_CACHE_MAX_MB", "500").strip()
    try:
        child_cache_max_mb = max(1, int(raw_cache_mb))
    except ValueError:
        child_cache_max_mb = 500

    raw_dispatch_only = _get("DISPATCH_ONLY", "false").strip().lower()
    dispatch_only = raw_dispatch_only in ("1", "true", "yes", "on")

    raw_tts_conc = _get("TTS_MAX_CONCURRENCY", "4").strip()
    try:
        tts_max_concurrency = max(1, min(8, int(raw_tts_conc)))
    except ValueError:
        tts_max_concurrency = 4

    raw_node_sr = _get("NODE_AUDIO_SAMPLE_RATE", "0").strip()
    try:
        parsed_sr = int(raw_node_sr)
        node_audio_sample_rate = parsed_sr if parsed_sr in (0, 16000, 22050, 44100) else 0
    except ValueError:
        node_audio_sample_rate = 0

    return {
        "node_role": node_role,
        "relay_gpio_pin": str(pin_profile["pin_name"]),
        "gpio_pin_name": str(pin_profile["pin_name"]),
        "gpio_physical_pin": int(pin_profile["physical_pin"]),
        "gpio_line_offset": int(pin_profile["line_offset"]),
        "pa_api_key": _get("PA_API_KEY", "").strip(),
        "node_token": _get("NODE_TOKEN", "").strip(),
        "master_ws_url": _get("MASTER_WS_URL", "").strip(),
        "node_id": _get("NODE_ID", "").strip(),
        "node_name": _get("NODE_NAME", "").strip(),
        "child_cache_max_mb": child_cache_max_mb,
        "dispatch_only": dispatch_only,
        "tts_max_concurrency": tts_max_concurrency,
        "node_audio_sample_rate": node_audio_sample_rate,
        "admin_username": _get("ADMIN_USERNAME", "admin").strip() or "admin",
        "admin_password": _get("ADMIN_PASSWORD", ""),
        "admin_password_hash": _get("ADMIN_PASSWORD_HASH", "").strip(),
        "session_secret": _get("SESSION_SECRET", "").strip(),
    }


_INITIAL_RUNTIME = load_runtime_config()
NODE_ROLE: str = _INITIAL_RUNTIME["node_role"]
RELAY_GPIO_PIN: str = _INITIAL_RUNTIME["relay_gpio_pin"]
GPIO_PIN_NAME = _INITIAL_RUNTIME["gpio_pin_name"]
GPIO_PHYSICAL_PIN = _INITIAL_RUNTIME["gpio_physical_pin"]
GPIO_LINE_OFFSET = _INITIAL_RUNTIME["gpio_line_offset"]
PA_API_KEY: str = _INITIAL_RUNTIME["pa_api_key"]
NODE_TOKEN: str = _INITIAL_RUNTIME["node_token"]
MASTER_WS_URL: str = _INITIAL_RUNTIME["master_ws_url"]
NODE_ID: str = _INITIAL_RUNTIME["node_id"]
NODE_NAME: str = _INITIAL_RUNTIME["node_name"]
CHILD_CACHE_MAX_MB: int = _INITIAL_RUNTIME["child_cache_max_mb"]
DISPATCH_ONLY: bool = _INITIAL_RUNTIME["dispatch_only"]
TTS_MAX_CONCURRENCY: int = _INITIAL_RUNTIME["tts_max_concurrency"]
NODE_AUDIO_SAMPLE_RATE: int = _INITIAL_RUNTIME["node_audio_sample_rate"]
ADMIN_USERNAME: str = _INITIAL_RUNTIME["admin_username"]
ADMIN_PASSWORD: str = _INITIAL_RUNTIME["admin_password"]
ADMIN_PASSWORD_HASH: str = _INITIAL_RUNTIME["admin_password_hash"]
SESSION_SECRET: str = _INITIAL_RUNTIME["session_secret"]
