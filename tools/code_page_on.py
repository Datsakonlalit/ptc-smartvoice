"""Turn on the code page of a Pi's website, for editing from far away: python tools/code_page_on.py <IP of the Pi>"""

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pi_link.common import StateStore, StudioError
from tools.pi_link.pi_ssh import PiSsh
from tools.safe_update import LiveJob, sign_in


def turn_on(pi: PiSsh, host: str, root_password: str, code_password: str) -> str:
    """The address of the page."""
    if len(code_password) < 10:
        raise StudioError("รหัสหน้าแก้ไขโค้ดต้องยาว 10 ตัวขึ้นไป", "ตั้งให้ต่างจากรหัสเข้าหน้าเว็บ")
    return pi.run(LiveJob(print), sign_in(pi, host, "root", root_password, print), "code_page", {"code_password": code_password})["url"]


def main() -> int:
    if len(sys.argv) != 2:
        print("ใช้แบบนี้: python tools/code_page_on.py <IP ของ Pi>")
        return 1
    pi = PiSsh(ROOT, StateStore(None), ROOT / "local_data" / "studio_known_hosts")
    try:
        root_password = getpass.getpass("รหัส root ของ Pi (ตัวอักษรจะไม่ขึ้น): ")
        code_password = getpass.getpass("ตั้งรหัสหน้าแก้ไขโค้ด 10 ตัวขึ้นไป: ")
        if getpass.getpass("พิมพ์รหัสหน้าแก้ไขโค้ดอีกครั้ง: ") != code_password:
            print("รหัสสองครั้งไม่ตรงกัน ยังไม่ได้เปลี่ยนอะไร")
            return 1
        print(f"เปิดแล้ว ใช้ได้ที่ {turn_on(pi, sys.argv[1], root_password, code_password)}")
        return 0
    except StudioError as exc:
        print(" ".join(part for part in (exc.message, exc.hint) if part))
        return 1
    finally:
        pi.close()


if __name__ == "__main__":
    raise SystemExit(main())
