"""Important values that can be changed in a form instead of in the code.

Only values that the running system really uses are listed. Values that the web page or the pairing overrides
(Wi-Fi, zone name, amplifier warm-up) are left out, because changing them in the code would do nothing.
"""

import re
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from app.codeedit.files import CodeEditError

_BOARD = "firmware/esp32c3_pa_node/src/"
_SPEECH = "app/audio/tts_thai.py"
# GPIO 5 and 6 are the built-in display, 2, 8 and 9 decide how the board starts, 18 and 19 are USB.
_PINS = tuple((str(n), f"GPIO{n}") for n in (0, 1, 3, 4, 7, 10, 20, 21))


@dataclass(frozen=True)
class Value:
    path: str
    name: str
    label: str
    help: str
    step: int  # step of the picture on the page
    unit: str = ""
    low: float = 0
    high: float = 0
    by: float = 1
    scale: int = 1  # the code counts in smaller units, e.g. milliseconds
    choices: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        return f"{self.path}:{self.name}"

    @property
    def is_pin(self) -> bool:
        return self.choices is _PINS

    def find(self, text: str) -> re.Match[str] | None:
        return re.search(rf"^(?:#define\s+|constexpr\s+\w+\s+)?{self.name}(?:\s*=\s*|[ \t]+)(true|false|\d+(?:\.\d+)?)", text, re.M)


VALUES = (
    Value(_BOARD + "config.h", "DEFAULT_VOLUME", "ระดับเสียงตอนเปิดเครื่อง", "ใช้ทุกครั้งที่บอร์ดเปิดใหม่ จนกว่าจะปรับจากหน้าเว็บ", 7, "%", 0, 100, 5),
    Value(_BOARD + "config.h", "RELAY_WATCHDOG_SEC", "ตัดไฟแอมป์เองเมื่อเปิดค้าง", "กันแอมป์ร้อน นับเมื่อไม่มีเสียงเล่น", 6, "วินาที", 60, 1800, 30),
    Value(_BOARD + "config.h", "RELAY_ACTIVE_LOW", "ชนิดของรีเลย์", "ถ้าแอมป์เปิดตอนที่ควรปิด ให้สลับเป็นอีกแบบ", 6,
          choices=(("true", "แบบ LOW"), ("false", "แบบ HIGH"))),
    Value(_BOARD + "config.h", "HEARTBEAT_INTERVAL_SEC", "แจ้งสถานะกลับ Pi ทุก", "ถี่ขึ้นเห็นสถานะเร็วขึ้น แต่ใช้ Wi-Fi มากขึ้น", 9, "วินาที", 5, 60, 5),
    Value(_BOARD + "wav_streamer.cpp", "kMaxHttpRetries", "ลองดึงไฟล์เสียงซ้ำ", "เพิ่มได้ถ้า Wi-Fi ที่จุดติดตั้งไม่นิ่ง", 7, "ครั้ง", 1, 6),
    Value(_BOARD + "oled_ui.cpp", "kPageRotateMs", "จอเล็กเปลี่ยนหน้าทุก", "หน้าจอบนบอร์ด ESP32", 5, "วินาที", 2, 20, scale=1000),
    Value(_BOARD + "config.h", "RELAY_PIN", "ขารีเลย์", "ต้องตรงกับสายที่ต่อจริง", 6, choices=_PINS),
    Value(_BOARD + "config.h", "I2S_BCK_PIN", "ขา BCK ของ PCM5102A", "ต้องตรงกับสายที่ต่อจริง", 8, choices=_PINS),
    Value(_BOARD + "config.h", "I2S_LCK_PIN", "ขา LCK ของ PCM5102A", "ต้องตรงกับสายที่ต่อจริง", 8, choices=_PINS),
    Value(_BOARD + "config.h", "I2S_DIN_PIN", "ขา DIN ของ PCM5102A", "ต้องตรงกับสายที่ต่อจริง", 8, choices=_PINS),
    Value(_SPEECH, "POST_CHIME_PAUSE_SEC", "เงียบหลังเสียงกริ่ง", "ก่อนเริ่มพูด", 3, "วินาที", 0, 5, 0.05),
    Value(_SPEECH, "INTER_ROUND_PAUSE_SEC", "เงียบระหว่างรอบ", "เมื่อตั้งให้พูดซ้ำ 2 หรือ 3 รอบ", 3, "วินาที", 0, 10, 0.1),
    Value(_SPEECH, "TRAILING_SILENCE_SEC", "เงียบท้ายประกาศ", "กันคำสุดท้ายขาด", 3, "วินาที", 0, 5, 0.1),
    Value("app/api/security.py", "SESSION_TTL_SECONDS", "เข้าสู่ระบบเว็บค้างได้", "ครบแล้วต้องใส่รหัสใหม่", 1, "ชั่วโมง", 1, 72),
    Value("app/devices/pairing.py", "CODE_TTL_SECONDS", "รหัสจับคู่บอร์ดใช้ได้นาน", "ตอนเพิ่มบอร์ดใหม่", 5, "นาที", 5, 60, 5),
    Value("app/db/database.py", "DB_BACKUPS_KEPT", "เก็บสำเนาฐานข้อมูล", "ใช้กู้เองเมื่อฐานข้อมูลเสีย", 2, "ชุด", 3, 30),
)

def ensure_board_config(root: Path) -> None:
    """A fresh copy from the internet has only the template: config.h can hold a Wi-Fi password, so it is never shared."""
    config = root / _BOARD / "config.h"
    template = config.with_name("config.h.example")
    if template.is_file() and not config.exists():
        config.write_bytes(template.read_bytes())


# Files behind each step of the picture on the page, step 1 first
STEP_FILES = (
    ("static/dashboard/js/11-studio.js", "static/dashboard/html/11-screen-studio.html", "app/api/security.py"),
    ("app/scheduler/scheduler_engine.py", "app/db/database.py"),
    ("app/audio/tts_thai.py",),
    ("app/api/main.py", "app/services/node_hub.py"),
    (_BOARD + "main.cpp", _BOARD + "pairing.cpp", _BOARD + "oled_ui.cpp"),
    (_BOARD + "relay_ctrl.cpp", _BOARD + "main.cpp"),
    (_BOARD + "wav_streamer.cpp",),
    (_BOARD + "config.h",),
    (_BOARD + "main.cpp", "app/services/node_hub.py", "static/dashboard/html/14-screen-history.html"),
)
_BY_KEY = {value.key: value for value in VALUES}


def get(key: str) -> Value:
    value = _BY_KEY.get(key)
    if value is None:
        raise CodeEditError("ไม่รู้จักค่านี้", 404)
    return value


def shown(value: Value, text: str) -> str | None:
    """The value as the form shows it, or None when the line was rewritten in the code."""
    match = value.find(text)
    if match is None:
        return None
    return match[1] if value.choices else f"{float(match[1]) / value.scale:g}"


def describe(value: Value, live: str, now: str) -> dict[str, Any] | None:
    current, match = shown(value, now), value.find(now)
    if current is None or match is None:
        return None
    return {
        "key": value.key, "path": value.path, "line": now.count("\n", 0, match.start()) + 1, "label": value.label, "help": value.help,
        "step": value.step, "unit": value.unit, "low": value.low, "high": value.high, "by": value.by,
        "choices": [{"value": v, "label": name} for v, name in value.choices],
        "value": current, "live": shown(value, live), "target": "esp32" if value.path.startswith("firmware/") else "pi",
    }


def change(value: Value, text: str, wanted: str) -> str:
    """The file text with the new value in it, or a refusal in plain words."""
    match = value.find(text)
    if match is None:
        raise CodeEditError("ไม่พบค่านี้ในไฟล์แล้ว เปิดไฟล์แล้วแก้ในโค้ดแทน", 409)
    if value.choices:
        if wanted not in dict(value.choices):
            raise CodeEditError("เลือกจากรายการเท่านั้น", 422)
        new = wanted
        if value.is_pin:
            for other in VALUES:
                if other.is_pin and other != value and other.path == value.path and shown(other, text) == new:
                    raise CodeEditError(f"GPIO{new} ใช้กับ{other.label}อยู่ เปลี่ยนขานั้นก่อน", 422)
    else:
        try:
            number = float(wanted)
        except ValueError:
            number = float("nan")
        if not value.low <= number <= value.high:  # also refuses "nan"
            raise CodeEditError(f"ใส่ตัวเลข {value.low:g} ถึง {value.high:g}", 422)
        if value.by >= 1 and number != int(number):
            raise CodeEditError("ใส่เป็นจำนวนเต็ม", 422)
        new = f"{number * value.scale:.2f}" if "." in match[1] else str(round(number * value.scale))
    return text[:match.start(1)] + new + text[match.end(1):]
