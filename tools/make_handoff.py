"""Makes one zip of the whole project to hand over: python tools/make_handoff.py

Leaves out passwords, logs, sound caches and build leftovers, and stops if a value from .env is found in any file.
"""

import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("app", "static", "tools", "setup", "firmware", "desktop-rust", "docs", "tests", "scripts", "assets")
FILES = ("README.md", "FEATURE_MAP.md", "main.py", "requirements.txt", "requirements-pc.txt", "requirements-master-lite.txt",
         ".gitignore", "0 วิธีติดตั้ง.txt", "1 Setup New PC.bat", "2 PTC Voice.bat", "dist/PTC Voice.exe")
SKIPPED = {"__pycache__", "target", "node_modules", ".pio", ".git", "gen", "_built", "local_data", ".pytest_cache"}
SECRETS = ("PA_API_KEY", "NODE_TOKEN", "SESSION_SECRET", "ADMIN_PASSWORD", "ADMIN_PASSWORD_HASH", "CODE_EDIT_PASSWORD_HASH")


def secret_values(root: Path) -> dict[str, bytes]:
    env = root / ".env"
    pairs = [line.split("=", 1) for line in env.read_text("utf-8").splitlines() if "=" in line] if env.is_file() else []
    values = {name.strip(): value.strip().strip("\"'").encode() for name, value in pairs}
    return {name: value for name, value in values.items() if name in SECRETS and len(value) >= 6}


def collect(root: Path) -> list[Path]:
    found = [root / name for name in FILES if (root / name).is_file()]
    for folder in FOLDERS:
        for path in sorted((root / folder).rglob("*")):
            parts = path.relative_to(root).parts
            if path.is_file() and not SKIPPED & set(parts) and not path.name.startswith(".env") and path.suffix not in (".pyc", ".log", ".db"):
                found.append(path)
    return found


def make(root: Path, target: Path) -> int:
    secrets = secret_values(root)
    files = collect(root)
    for path in files:
        data = path.read_bytes()
        for name, value in secrets.items():
            if value in data:
                raise SystemExit(f"หยุดไว้ก่อน: พบค่า {name} จาก .env ในไฟล์ {path.relative_to(root)} ลบออกก่อนแล้วทำใหม่")
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in files:
            bundle.write(path, Path("PTC-SmartVoice") / path.relative_to(root))
    return len(files)


if __name__ == "__main__":
    out = ROOT / "dist" / f"PTC-SmartVoice-{date.today():%Y-%m-%d}.zip"
    count = make(ROOT, out)
    print(f"เสร็จแล้ว: {out} ({count} ไฟล์, {out.stat().st_size / 1e6:.0f} MB) ไม่มีรหัสผ่านอยู่ข้างใน ส่งรหัสให้คนรับช่วงแยกต่างหาก")
    sys.exit(0)
