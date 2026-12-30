"""ตั้ง Wi-Fi และที่อยู่เครื่องแม่ให้ ESP32 ผ่านสาย USB (ถามรหัส Wi-Fi แบบไม่แสดงบนจอ)

python tools/esp32_wifi.py --ssid SITE_WIFI --master 192.168.102.98
Wi-Fi อื่นที่บอร์ดจำไว้แล้วจะยังอยู่ (จำได้สูงสุด 4 ชื่อ)
"""

import argparse
import getpass
import json
import sys
import time

import serial
import serial.tools.list_ports

ESPRESSIF_USB_VID = 0x303A


def find_port() -> str:
    ports = [p.device for p in serial.tools.list_ports.comports() if p.vid == ESPRESSIF_USB_VID]
    if len(ports) != 1:
        raise SystemExit("ไม่พบ ESP32" if not ports else f"พบ ESP32 หลายตัว {ports} กรุณาระบุ --port")
    return ports[0]


def ask(link: serial.Serial, command: dict, key: str, wait: float = 15.0) -> dict:
    """Send one command and return the first JSON reply that contains key."""
    end = time.time() + wait
    next_send = 0.0
    while time.time() < end:
        if time.time() >= next_send:
            link.write((json.dumps(command, separators=(",", ":")) + "\n").encode())
            next_send = time.time() + 6
        line = link.readline().decode("utf-8", "replace").strip()
        if line.startswith("{"):
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if key in reply:
                return reply
    raise SystemExit("บอร์ดไม่ตอบ ลองถอดและเสียบสาย USB ใหม่")


def ask_password(ssid: str) -> str:
    """Ask until the password is long enough for WPA2, showing * for each key when Python can."""
    hidden = {"echo_char": "*"} if sys.version_info >= (3, 14) else {}
    while True:
        password = getpass.getpass(f"รหัส Wi-Fi {ssid} แล้วกด Enter: ", **hidden).strip()
        if len(password) >= 8:
            return password
        print(f"ได้รับ {len(password)} ตัว ต้องอย่างน้อย 8 ตัว พิมพ์ใหม่ที่นี่ได้เลย", flush=True)


def ask_password_window(ssid: str) -> str:
    """Same question in a window on top of everything else."""
    import tkinter
    from tkinter import simpledialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    question = f"รหัส Wi-Fi {ssid}"
    while True:
        password = simpledialog.askstring("ตั้งค่า Wi-Fi ให้ ESP32", question, show="*", parent=root)
        if password is None:
            raise SystemExit("ยกเลิก ยังไม่ได้เปลี่ยนรหัสในบอร์ด")
        password = password.strip()
        if len(password) >= 8:
            root.destroy()
            return password
        question = f"ได้รับ {len(password)} ตัว ต้องอย่างน้อย 8 ตัว\nรหัส Wi-Fi {ssid}"


def merge_profiles(saved: list[dict], ssid: str, password: str | None, master: str, port: int) -> list[dict]:
    """Put ssid first and keep the other networks. Passwords left out are kept by the board."""
    entry = {"ssid": ssid, "master_host": master, "master_port": port}
    if password:
        entry["pass"] = password
    others = [{k: p[k] for k in ("ssid", "master_host", "master_port")} for p in saved if p["ssid"] != ssid]
    return [entry, *others][:4]


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument("--ssid", required=True)
    cli.add_argument("--master", required=True)
    cli.add_argument("--master-port", type=int, default=8000)
    cli.add_argument("--port")
    cli.add_argument("--keep-password", action="store_true", help="แก้เฉพาะที่อยู่เครื่องแม่")
    cli.add_argument("--window", action="store_true", help="ถามรหัสด้วยกล่องข้อความแทน Terminal")
    args = cli.parse_args()

    password = None
    if not args.keep_password:
        password = ask_password_window(args.ssid) if args.window else ask_password(args.ssid)

    link = serial.Serial()
    link.port, link.baudrate, link.timeout = args.port or find_port(), 115200, 0.3
    link.dtr, link.rts = True, False
    link.open()
    with link:
        info = ask(link, {"cmd": "get_info"}, "wifi_profiles")
        profiles = merge_profiles(info["wifi_profiles"], args.ssid, password, args.master, args.master_port)
        ask(link, {"cmd": "set_wifi_mode", "wifi_mode": "auto", "preferred_ssid": "", "wifi_profiles": profiles}, "reconnecting")
        print("บันทึกแล้ว กำลังต่อ Wi-Fi อาจใช้เวลาถึง 2 นาที...", flush=True)
        end = time.time() + 120
        while time.time() < end:
            info = ask(link, {"cmd": "get_info"}, "ws_connected")
            if info["ws_connected"]:
                print(f"สำเร็จ: {info['node_id']} ต่อ {info['active_ssid']} แล้ว และเชื่อมเครื่องแม่ {info['master_host']}")
                return
            time.sleep(3)
    if info.get("ip") not in (None, "", "0.0.0.0"):
        raise SystemExit(f"ต่อ Wi-Fi ได้แล้ว (IP {info['ip']}) แต่ยังติดต่อเครื่องแม่ {args.master} ไม่ได้")
    raise SystemExit(f"ยังต่อ Wi-Fi ไม่ได้ (รหัสเหตุผล {info.get('wifi_reason')}, สัญญาณ {info.get('rssi')} dBm) ตรวจรหัส Wi-Fi แล้วลองใหม่")


if __name__ == "__main__":
    main()
