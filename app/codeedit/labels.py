"""Plain Thai names for folders and files, so nobody has to know the code to find a text or a colour."""

_GROUPS = (
    ("firmware/", "ไฟล์ที่ลงใน ESP32"),
    ("static/dashboard/html/", "ข้อความและปุ่มบนหน้าเว็บ"),
    ("static/dashboard/css/", "สีและหน้าตาเว็บ"),
    ("static/dashboard/js/", "การทำงานของปุ่ม"),
    ("static/", "หน้าแรกและหน้าเข้าสู่ระบบ"),
    ("app/audio/", "เสียงพูดและเสียงประกาศ"),
    ("app/scheduler/", "ตารางเวลาประกาศ"),
    ("app/devices/", "การเพิ่มบอร์ดใหม่"),
    ("app/services/", "การติดต่อกับบอร์ด"),
    ("app/hardware/", "รีเลย์ นาฬิกา และอุปกรณ์"),
    ("app/api/", "คำสั่งของเว็บ (API)"),
    ("app/db/", "ฐานข้อมูล"),
    ("app/", "ส่วนกลางของระบบ"),
    ("desktop-rust/dist/", "หน้าตา PTC Voice (เห็นผลเมื่อสร้างโปรแกรมใหม่)"),
    ("tools/", "คำสั่งเบื้องหลัง PTC Voice"),
    ("docs/", "คู่มือ"),
)

_LABELS = {
    "firmware/esp32c3_pa_node/src/config.h": "ขาที่ต่อสายและค่าของบอร์ด",
    "firmware/esp32c3_pa_node/src/main.cpp": "โปรแกรมหลัก รับคำสั่งจาก Pi",
    "firmware/esp32c3_pa_node/src/wav_streamer.cpp": "ดึงไฟล์เสียงและเล่นออกลำโพง",
    "firmware/esp32c3_pa_node/src/relay_ctrl.cpp": "เปิดปิดไฟแอมป์ (รีเลย์)",
    "firmware/esp32c3_pa_node/src/oled_ui.cpp": "หน้าจอเล็กบนบอร์ด",
    "firmware/esp32c3_pa_node/src/pairing.cpp": "จับคู่กับ Pi ครั้งแรก",
    "firmware/esp32c3_pa_node/src/setup_page.h": "หน้าตั้งค่าของบอร์ดบนมือถือ",
    "firmware/esp32c3_pa_node/src/wav_streamer.h": "ส่วนประกอบของการเล่นเสียง",
    "firmware/esp32c3_pa_node/src/relay_ctrl.h": "ส่วนประกอบของรีเลย์",
    "firmware/esp32c3_pa_node/src/oled_ui.h": "ส่วนประกอบของหน้าจอเล็ก",
    "firmware/esp32c3_pa_node/src/pairing.h": "ส่วนประกอบของการจับคู่",
    "docs/HANDOFF.md": "คู่มือรับช่วงต่อ",
    "docs/MOVE_BOARD.md": "คู่มือย้ายไป Pi ตัวใหม่",
    "docs/DEVELOPER_GUIDE.md": "คู่มือแก้โค้ดและเพิ่มบอร์ด",
    "static/index.html": "โครงหน้าควบคุม (ลำดับไฟล์)",
    "static/landing.html": "หน้าแรกก่อนเข้าสู่ระบบ",
    "static/login.html": "หน้าเข้าสู่ระบบ",
    "static/dashboard/html/01-topbar.html": "แถบบน",
    "static/dashboard/html/02-navigation.html": "เมนู",
    "static/dashboard/html/10-screen-calendar.html": "หน้าตารางประกาศ",
    "static/dashboard/html/11-screen-studio.html": "หน้าสตูดิโอ",
    "static/dashboard/html/12-screen-presets.html": "หน้าคลังข้อความ",
    "static/dashboard/html/13-screen-holidays.html": "หน้าวันหยุด",
    "static/dashboard/html/14-screen-history.html": "หน้าประวัติการประกาศ",
    "static/dashboard/html/15-screen-settings.html": "หน้าตั้งค่า",
    "static/dashboard/html/20-dialogs.html": "หน้าต่างยืนยันต่าง ๆ",
    "static/dashboard/html/21-add-board.html": "หน้าต่างเพิ่มบอร์ด",
    "static/dashboard/css/01-theme-base.css": "สีหลักและตัวอักษร",
    "static/dashboard/js/11-studio.js": "การทำงานของหน้าสตูดิโอ",
    "app/api/main.py": "คำสั่งหลักทั้งหมดของเว็บ",
    "app/api/security.py": "การเข้าสู่ระบบ",
    "app/audio/tts_thai.py": "เสียงพูดภาษาไทย",
    "app/audio/audio_driver.py": "การเล่นเสียง",
    "app/core/config.py": "ค่าเริ่มต้นของระบบ",
    "app/db/database.py": "การเก็บข้อมูล",
    "app/devices/pairing.py": "รหัสจับคู่บอร์ด",
    "app/scheduler/scheduler_engine.py": "ลำดับและเวลาประกาศ",
    "app/services/node_hub.py": "รับส่งคำสั่งกับบอร์ด",
    "desktop-rust/dist/index.html": "ทุกหน้าของ PTC Voice",
    "tools/pa_bridge_worker.py": "ตัวรับคำสั่งจาก PTC Voice",
    "tools/safe_update.py": "การอัปเดต Pi",
    "app/services/child_agent_lite.py": "โปรแกรมบน Pi ลูก",
}


def group_order(path: str) -> int:
    """What people change most often comes first."""
    return next((i for i, (prefix, _) in enumerate(_GROUPS) if path.startswith(prefix)), len(_GROUPS))


def describe(path: str) -> tuple[str, str]:
    """(group, description) of a file; the description is empty when there is none."""
    group = next((name for prefix, name in _GROUPS if path.startswith(prefix)), "อื่น ๆ")
    return group, _LABELS.get(path, "")
