"""Makes a new computer ready for PTC Voice: installs the missing parts and reports in plain words."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("fastapi", "uvicorn", "multipart", "websockets", "apscheduler", "edge_tts", "gtts", "aiosqlite", "paramiko", "scp",
           "serial", "esptool", "platformio", "pytest", "httpx")


def missing() -> list[str]:
    importlib.invalidate_caches()
    return [name for name in MODULES if importlib.util.find_spec(name) is None]


def main() -> int:
    if sys.version_info < (3, 11):
        print(f"ต้องใช้ Python 3.11 ขึ้นไป เครื่องนี้มี {sys.version.split()[0]} ลงใหม่จาก python.org แล้วเปิดไฟล์นี้อีกครั้ง")
        return 1
    if missing():
        print("กำลังลงส่วนประกอบที่ขาด ใช้เวลา 1 ถึง 5 นาที ต้องต่ออินเทอร์เน็ต")
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", str(ROOT / "requirements-pc.txt")], check=False)
    left = missing()
    voice = ROOT / "dist" / "PTC Voice.exe"
    results = (
        (not left, "ส่วนประกอบของ Python ครบ", f"ยังขาด {', '.join(left)} ตรวจอินเทอร์เน็ตแล้วเปิดไฟล์นี้อีกครั้ง"),
        ((ROOT / "app" / "api" / "main.py").is_file(), "โค้ดของระบบครบ", "ไม่พบโฟลเดอร์ app คัดลอกโฟลเดอร์โปรเจกต์มาให้ครบ"),
        (voice.is_file(), "มีโปรแกรม PTC Voice", "ไม่พบ dist\\PTC Voice.exe คัดลอกมาจากคอมเครื่องเดิม"),
        (bool(shutil.which("ffmpeg")), "มี ffmpeg", "ไม่มี ffmpeg คุมบอร์ดและแก้โค้ดได้ตามปกติ แต่ลองสร้างเสียงบนคอมนี้ไม่ได้ (ลงด้วย: winget install Gyan.FFmpeg)"),
    )
    print()
    for ok, good, bad in results:
        print(f"[ผ่าน]   {good}" if ok else f"[ยังไม่ครบ] {bad}")
    ready = all(ok for ok, *_ in results[:3])
    print("\nพร้อมใช้แล้ว เปิด \"2 PTC Voice.bat\" ได้เลย" if ready else "\nยังไม่พร้อม ทำตามข้อที่ยังไม่ครบก่อน")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
