"""Update the program on a Pi master for PTC Voice.

The Pi keeps a backup, checks that the new program answers, and puts the old one back by itself when it does not.
The work runs on the Pi, so it also finishes when this PC loses the network.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tools.pi_link.common import StateStore, StudioError, http_json
from tools.pi_link.jobs import Job
from tools.pi_link.pi_ssh import APP_PORT, PiSsh

STEPS = 8  # usual number of steps, only for the progress bar


class LiveJob(Job):
    """Sends every step and log line on at once: PTC Voice shows them while the work runs."""

    def __init__(self, on_log: Callable[[str], None]) -> None:
        super().__init__("update", "อัปเดตโปรแกรมบน Pi")
        self._on_log = on_log

    def step(self, step_id: str, label: str = "") -> None:
        super().step(step_id, label)
        self._on_log(f"[{min(len(self.steps), STEPS)}/{STEPS}] {label}")

    def log(self, line: str) -> None:
        super().log(line)
        line = self.clean(line).strip()
        # "== ..." lines are the step names shown above.
        if line and not line.startswith("==") and not re.fullmatch(r"UPDATE_[A-Z_]+.*", line):
            self._on_log(line)


def sign_in(pi: PiSsh, host: str, user: str, password: str, on_log: Callable[[str], None]) -> Any:
    try:
        key = pi.check_key(host)
    except StudioError as exc:
        if exc.code != "key_changed":
            raise
        raise StudioError(
            exc.message, "ตรวจ IP ก่อน ถ้าเพิ่งลงระบบใหม่บน Pi ให้ลบไฟล์ local_data/studio_known_hosts แล้วลองใหม่", code=exc.code,
        ) from exc
    if key["status"] == "new":
        on_log(f"ต่อ {host} เป็นครั้งแรก จำเครื่องนี้ไว้แล้ว ครั้งหน้าจะเตือนถ้าเป็นคนละเครื่อง")
    return pi.session(pi.login(host, user, password, key["fingerprint"])["session"])


def _refuse_during_announcement(host: str, http: Callable[..., tuple[int, dict[str, Any]]]) -> None:
    """The update restarts the program. A Pi that does not answer may need the update, so silence is no reason to stop."""
    status, reply = http("GET", host, 443 if host.endswith(".ts.net") else APP_PORT, "/api/public/overview", timeout=5.0)
    if status == 200 and str(reply.get("system_state") or "STANDBY") != "STANDBY":
        raise StudioError("ตอนนี้ Pi กำลังประกาศอยู่ ยังไม่ได้เปลี่ยนอะไร", "รอให้ประกาศจบ แล้วกดอัปเดตอีกครั้ง", code="announcing")


def update_master(
    repo_root: Path, host: str, username: str, password: str, port: int = 22,
    on_log: Callable[[str], None] = lambda _line: None, pi: PiSsh | None = None,
) -> dict[str, Any]:
    """Result for PTC Voice: ok is True only when the new program really answers."""
    root = Path(repo_root).resolve()
    pi = pi or PiSsh(root, StateStore(None), root / "local_data" / "studio_known_hosts", port=port, http=http_json)
    try:
        for part in ("app/api/main.py", "static/index.html", "setup/update-pi/install.sh"):
            if not (root / part).is_file():
                raise StudioError(f"ไม่พบไฟล์ {part} บนคอมเครื่องนี้ ยังไม่ได้เปลี่ยนอะไรบน Pi", code="incomplete")
        _refuse_during_announcement(host, pi.http)
        session = sign_in(pi, host, username or "root", password, on_log)
        result = pi.run(LiveJob(on_log), session, "update", {})
    except StudioError as exc:
        return {"ok": False, "host": host, "outcome": exc.code, "error": " ".join(p for p in (exc.message, exc.hint) if p), "streamed": True}
    finally:
        pi.close()
    outcome = {"host": host, **result, "streamed": True}
    if result["outcome"] == "ok":
        on_log(f"อัปเดตสำเร็จ รุ่น {result['version']} เปิดใช้งานแล้ว")
        return {"ok": True, **outcome}
    if result["outcome"] == "rolled_back":
        reason = f" ({result['reason']})" if result.get("reason") else ""
        return {"ok": False, **outcome, "error": f"โค้ดใหม่เปิดไม่ขึ้น Pi ย้อนกลับไปใช้โปรแกรมเดิมให้แล้ว ระบบประกาศใช้งานได้ตามเดิม{reason}"}
    return {"ok": False, **outcome, "error": f"อัปเดตบน Pi เสร็จแล้ว แต่คอมเครื่องนี้เปิดหน้าเว็บ {host} ไม่ได้ ตรวจว่าคอมอยู่วงเดียวกับ Pi"}
