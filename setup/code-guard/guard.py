#!/usr/bin/env python3
"""Puts the previous version back when a version published from the code page does not work.

Installed outside the program folder (/usr/local/lib/ptc-code-guard) and never editable from the page.
Uses only the standard library and old syntax, because it must run when everything else is broken.

  guard.py start    before every start of the service (systemd ExecStartPre=-)
  guard.py watch    separate unit: waits, then rolls back a version that hangs
  guard.py settle   before a program update: roll back whatever is still unconfirmed

pending.json is written by the page before it changes files, and removed by the program after 20 healthy seconds:
  {"version": id, "state": "applying" | "restarting", "starts": 0, "reason": ""}
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time

WATCH_UNIT = "ptc-code-guard-watch.service"


def log(text):
    print("code-guard: " + text)
    sys.stdout.flush()


def read_json(path):
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_atomic(path, data, mode):
    tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".guard")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def write_json(path, data):
    write_atomic(path, json.dumps(data).encode("utf-8"), 0o600)


@contextlib.contextmanager
def single(data_dir):
    """Only one guard at a time; carries on after ten seconds rather than blocking the start of the service."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(os.path.join(data_dir, "guard.lock"), "w") as handle:
        for _ in range(20):
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.5)
        yield


class Guard:
    def __init__(self, options):
        self.root = os.path.realpath(options.root)
        self.data = options.data
        self.service = options.service
        self.seconds = options.seconds
        self.marker = os.path.join(self.data, "pending.json")
        self.versions = os.path.join(self.data, "versions")

    # ---- restoring ----

    def unfinished_version(self):
        """Newest version that was never confirmed; used when the marker itself is damaged."""
        try:
            names = sorted(os.listdir(self.versions), reverse=True)
        except OSError:
            return ""
        for name in names[:3]:
            status = read_json(os.path.join(self.versions, name, "meta.json")).get("status")
            if status in ("applying", "restarting"):
                return name
        return ""

    def target(self, rel):
        """Real path inside app/ or static/, or None for anything suspicious."""
        parts = rel.split("/")
        if parts[0] not in ("app", "static") or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
            return None
        path = os.path.join(self.root, *parts)
        inside = os.path.realpath(os.path.dirname(path)).startswith(self.root + os.sep)
        return path if inside and not os.path.islink(path) else None

    def restore(self, version, reason):
        folder = os.path.join(self.versions, version)
        meta = read_json(os.path.join(folder, "meta.json"))
        if meta.get("status") == "live":
            self.forget()
            return
        failed = 0
        for item in meta.get("files", []):
            rel = str(item.get("path", ""))
            path = self.target(rel)
            try:
                if path is None:
                    raise ValueError("path not allowed")
                self.restore_file(os.path.join(folder, "before", *rel.split("/")), path, item.get("before_sha", ""))
            except (OSError, ValueError) as error:
                failed += 1
                log("could not restore %s: %s" % (rel, error))
        if meta:
            if failed:
                reason += " (คืนไฟล์ไม่ได้ %d ไฟล์)" % failed
            meta.update(status="rolled_back", reason=reason)
            write_json(os.path.join(folder, "meta.json"), meta)
        self.forget()
        log("restored the files from before version " + version)

    def restore_file(self, saved, path, expected):
        if not expected:
            if os.path.exists(path):
                os.remove(path)
            return
        with open(saved, "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("backup is damaged")
        write_atomic(path, data, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)

    def forget(self):
        try:
            os.remove(self.marker)
        except FileNotFoundError:
            pass

    # ---- commands ----

    def start(self):
        if not os.path.exists(self.marker):
            return
        with single(self.data):
            marker = read_json(self.marker)
            version = str(marker.get("version", ""))
            if not version or os.path.basename(version) != version or marker.get("state") not in ("applying", "restarting"):
                log("the marker is damaged")
                version = self.unfinished_version()
                if version:
                    self.restore(version, "ไฟล์สถานะเสียหาย อาจเพราะเครื่องดับ")
                self.forget()
                return
            if marker["state"] == "applying":
                self.restore(version, "เครื่องดับระหว่างเปลี่ยนไฟล์")
                return
            starts = marker.get("starts")
            if isinstance(starts, int) and starts < 1:
                marker.update(starts=starts + 1, boot=boot_id())
                write_json(self.marker, marker)
                log("first start of version " + version)
                run(["systemctl", "--no-block", "restart", WATCH_UNIT])
                return
            self.restore(version, self.why_it_failed(marker))

    def why_it_failed(self, marker):
        if marker.get("reason"):
            return str(marker["reason"])
        if marker.get("boot") and marker["boot"] != boot_id():
            return "เครื่องดับหรือเปิดใหม่ก่อนที่จะตรวจเสร็จว่าใช้งานได้"
        errors = re.findall(r"^\w*(?:Error|Exception)\b.*$", run(["journalctl", "-u", self.service, "-n", "80", "-o", "cat", "--no-pager"]), re.M)
        return "โปรแกรมปิดตัวเองหลังเปิดรุ่นใหม่" + (": " + errors[-1][:200] if errors else "")

    def watch(self):
        """The version hangs when nothing clears the marker in time: restore, then replace the stuck process."""
        version = read_json(self.marker).get("version")
        deadline = time.monotonic() + self.seconds
        while time.monotonic() < deadline:
            if not os.path.exists(self.marker):
                return
            time.sleep(min(1.0, self.seconds / 10.0))
        with single(self.data):
            if not version or read_json(self.marker).get("version") != version:
                return
            self.restore(version, "โปรแกรมค้าง เปิดแล้วไม่พร้อมใช้งานภายในเวลาที่กำหนด")
        # A stuck program does not react to a normal stop.
        run(["systemctl", "kill", "-s", "SIGKILL", self.service])
        run(["systemctl", "--no-block", "restart", self.service])

    def settle(self):
        if os.path.exists(self.marker):
            with single(self.data):
                version = str(read_json(self.marker).get("version", "")) or self.unfinished_version()
                if version and os.path.basename(version) == version:
                    self.restore(version, "มีการอัปเดตโปรแกรมก่อนที่จะตรวจเสร็จว่าใช้งานได้")
                self.forget()


def boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def run(command):
    """Output of a system command; empty when it is missing or fails."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        return done.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("start", "watch", "settle"))
    parser.add_argument("--root", default="/opt/orangepi-pa")
    parser.add_argument("--data", default="/var/lib/orangepi-pa/code-edit")
    parser.add_argument("--service", default="ptc-smartvoice-master")
    parser.add_argument("--seconds", type=float, default=100.0)
    options = parser.parse_args()
    try:
        getattr(Guard(options), options.command)()
    except Exception as error:  # the service must start whatever happens here
        log("ignored: %r" % (error,))


if __name__ == "__main__":
    main()
