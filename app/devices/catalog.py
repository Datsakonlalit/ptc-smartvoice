"""ชนิดบอร์ดที่ระบบรู้จัก และคำสั่งที่บอร์ดแต่ละชนิดรับได้

เพิ่มบอร์ดชนิดใหม่: เพิ่ม 1 รายการใน DEVICE_KINDS แล้วให้โปรแกรมบนบอร์ดนั้น
คุยตามโปรโตคอลใน docs/DEVELOPER_GUIDE.md
"""

from typing import Any

DEVICE_KINDS: dict[str, dict[str, str]] = {
    "esp32": {"label": "ESP32-C3 + PCM5102", "id_prefix": "esp32-zone"},
    "pi": {"label": "Orange Pi / Raspberry Pi", "id_prefix": "pi-zone"},
}

BASE_COMMANDS = {
    "play_now", "prepare", "emergency_stop", "relay_manual", "set_volume", "time_sync", "heartbeat_ack",
}


def supports(meta: dict[str, Any] | None, command: str) -> bool:
    """Whether a connected board understands a command.

    New agents list their own capabilities. Older Pi agents silently ignored
    anything outside BASE_COMMANDS, so those commands are refused for them.
    """
    if command in BASE_COMMANDS:
        return True
    info = meta or {}
    listed = info.get("capabilities")
    if listed is not None:
        return command in listed
    app_version = str(info.get("app_version") or "").lower()
    return not app_version or app_version.startswith("esp32")
