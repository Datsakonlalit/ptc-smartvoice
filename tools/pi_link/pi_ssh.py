"""The Pi over the network: find it, sign in with a checked host key, look at it, run the project's own setup scripts.

Scripts run detached on the Pi and write to a log file. When the network drops, the work goes on and we read on later.
"""

import base64
import hashlib
import io
import re
import secrets
import shlex
import socket
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import paramiko

from .common import PROTECTED_ADDRESSES, HttpJson, StateStore, StudioError, check_host, check_master, http_json, protected_error
from .jobs import Job

APP_PORT = 8000

RECONNECT_SECONDS = 300
SESSION_IDLE_SECONDS = 2 * 3600

class LinkLost(Exception):
    """The connection dropped. Work already started on the Pi may still be running."""


class SshLink:
    """A connected SSH transport. Nothing is trusted or signed in until the caller has checked `key`."""

    def __init__(self, transport: paramiko.Transport):
        self._transport = transport
        self.key: paramiko.PKey = transport.get_remote_server_key()

    def login(self, user: str, password: str) -> bool:
        try:
            self._transport.auth_password(user, password)
        except paramiko.AuthenticationException:
            return False
        except (paramiko.SSHException, EOFError, OSError) as exc:
            raise LinkLost from exc
        self._transport.set_keepalive(15)
        return True

    def run(self, command: str, stdin: bytes = b"", timeout: float = 40) -> tuple[int, bytes]:
        try:
            channel = self._transport.open_session(timeout=timeout)
            channel.settimeout(timeout)
            channel.set_combine_stderr(True)
            channel.exec_command(command)
            if stdin:
                channel.sendall(stdin)
            channel.shutdown_write()
            output = b""
            while chunk := channel.recv(65536):
                output += chunk
            if not channel.status_event.wait(timeout):
                raise LinkLost
            code = channel.recv_exit_status()
            # A cut connection also ends the output and gives -1: that says nothing about the command itself.
            if code == -1:
                self._transport.join(1)  # it closes the channels first and only then ends
                if not self._transport.is_active():
                    raise LinkLost
            return code, output
        except (paramiko.SSHException, EOFError, OSError) as exc:
            raise LinkLost from exc

    def close(self) -> None:
        self._transport.close()


def open_link(host: str, port: int, known_types: list[str]) -> SshLink:
    """Exchange keys only. Known key types go first so a familiar machine shows its familiar key."""
    sock = socket.create_connection((host, port), timeout=8)
    if sock.getpeername()[0] in PROTECTED_ADDRESSES:
        sock.close()
        raise protected_error(host)
    transport = paramiko.Transport(sock)
    try:
        options = transport.get_security_options()
        families = tuple("rsa" if t == "ssh-rsa" else t for t in known_types)
        options.key_types = tuple(sorted(options.key_types, key=lambda t: not t.startswith(families) if families else False))
        transport.start_client(timeout=12)
        return SshLink(transport)
    except (paramiko.SSHException, EOFError, OSError):
        transport.close()
        raise


def fingerprint(key: paramiko.PKey) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


class KnownHosts:
    def __init__(self, path: Path | None):
        self._path = path
        self._keys = paramiko.HostKeys(str(path)) if path and path.is_file() else paramiko.HostKeys()
        self._lock = threading.Lock()

    def of(self, host: str) -> list[paramiko.PKey]:
        with self._lock:
            entry = self._keys.lookup(host)
            return [entry[kind] for kind in entry.keys()] if entry else []

    def remember(self, host: str, key: paramiko.PKey) -> None:
        with self._lock:
            self._keys.add(host, key.get_name(), key)
            self._save()

    def forget(self, host: str) -> None:
        with self._lock:
            if self._keys.lookup(host) is not None:
                kept = paramiko.HostKeys()
                for name in self._keys.keys():
                    if name != host:
                        for kind, key in self._keys[name].items():
                            kept.add(name, kind, key)
                self._keys = kept
                self._save()

    def _save(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._keys.save(str(self._path))


# --- packages for the Pi ---


def make_package(entries: dict[str, Path | bytes]) -> bytes:
    """tar.gz owned by root. Shell scripts get LF line ends, caches stay out."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=6) as tar:
        def add(name: str, data: bytes) -> None:
            if name.endswith(".sh"):
                data = data.replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))

        for name, source in entries.items():
            if isinstance(source, bytes):
                add(name, source)
            elif source.is_file():
                add(name, source.read_bytes())
            else:
                for path in sorted(source.rglob("*")):
                    if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc" and path.name != ".env":
                        add(f"{name}/{path.relative_to(source).as_posix()}", path.read_bytes())
    return buffer.getvalue()


def hash_code_password(password: str) -> str:
    """Same format as app/codeedit/access.py: the salt is used as text."""
    salt = secrets.token_hex(16)
    rounds = 260_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), rounds)
    return f"pbkdf2_sha256${rounds}${salt}${digest.hex()}"


@dataclass
class PiSession:
    host: str
    user: str
    password: str = field(repr=False)
    link: Any = field(repr=False)
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    sudo: str = "root"  # root | free | password
    seen: float = 0.0


class PiSsh:
    def __init__(
        self, base_dir: Path, state: StateStore, known_hosts: Path | None, *, port: int = 22,
        connect: Callable[[str, int, list[str]], Any] = open_link, http: HttpJson = http_json,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_dir, self.state, self._port = base_dir, state, port
        self.known = KnownHosts(known_hosts)
        self._connect, self.http = connect, http
        self._clock, self._sleep = clock, sleep
        self._sessions: dict[str, PiSession] = {}

    # --- sign in ---

    def _name(self, host: str) -> str:
        return host if self._port == 22 else f"[{host}]:{self._port}"

    def _reach(self, host: str) -> Any:
        try:
            return self._connect(host, self._port, [k.get_name() for k in self.known.of(self._name(host))])
        except (paramiko.SSHException, EOFError, OSError) as exc:
            raise StudioError(
                f"ติดต่อ {host} ไม่ได้", "ตรวจว่า Pi เปิดอยู่ (หลังเสียบไฟรอ 1 ถึง 2 นาที) และคอมต่อ Wi-Fi วงเดียวกับ Pi", code="unreachable", field="host",
            ) from exc

    def _trust(self, host: str, key: paramiko.PKey, accepted: str = "") -> None:
        """Raise unless this machine is known, or the user has just accepted exactly this key."""
        name, shown = self._name(host), fingerprint(key)
        known = self.known.of(name)
        if any(k.asbytes() == key.asbytes() for k in known):
            return
        if known:
            raise StudioError(
                f"เครื่องที่ {host} ไม่ใช่เครื่องเดิมที่เคยต่อ",
                "ถ้าเพิ่งลงระบบใหม่บน Pi หรือเปลี่ยนเครื่อง ลบไฟล์ local_data/studio_known_hosts แล้วลองใหม่ ถ้าไม่ได้เปลี่ยนอะไร อย่าใส่รหัส ให้ตรวจเลขที่อยู่ก่อน",
                code="key_changed", data={"fingerprint": shown, "old": [fingerprint(k) for k in known]},
            )
        if accepted != shown:
            raise StudioError(
                f"ต่อ {host} เป็นครั้งแรก", "ถ้านี่คือ Pi ของคุณ กดยืนยัน โปรแกรมจะจำเครื่องนี้ไว้และเตือนถ้าถูกเปลี่ยน",
                code="key_new", data={"fingerprint": shown},
            )
        self.known.remember(name, key)

    def check_key(self, raw_host: str) -> dict[str, Any]:
        """Reach the machine and check who it is, before any password is typed."""
        host = check_host(raw_host)
        link = self._reach(host)
        try:
            self._trust(host, link.key)
            return {"status": "known", "host": host, "fingerprint": fingerprint(link.key)}
        except StudioError as exc:
            if exc.code == "key_new":
                return {"status": "new", "host": host, "fingerprint": exc.data["fingerprint"]}
            raise
        finally:
            link.close()

    def forget(self, raw_host: str) -> dict[str, Any]:
        self.known.forget(self._name(check_host(raw_host)))
        return {"ok": True}

    def login(self, raw_host: str, user: str, password: str, accepted: str = "") -> dict[str, Any]:
        host = check_host(raw_host)
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
            raise StudioError("ชื่อผู้ใช้ไม่ถูกต้อง", "ปกติใช้ root", code="bad_user", field="user")
        link = self._reach(host)
        try:
            self._trust(host, link.key, accepted)
            signed_in = link.login(user, password)
        except LinkLost as exc:
            link.close()
            raise StudioError(f"{host} ตัดการเชื่อมต่อ", "รอ 1 นาทีแล้วลองใหม่", code="unreachable") from exc
        except StudioError:
            link.close()
            raise
        if not signed_in:
            link.close()
            raise StudioError(
                "ชื่อผู้ใช้หรือรหัสไม่ถูกต้อง", "กดปุ่มแสดงรหัสเพื่อตรวจตัวสะกดและภาษาแป้นพิมพ์ เครื่องใหม่มักใช้ root กับรหัส orangepi หรือ 1234 บางระบบไม่ให้ root เข้า ให้ใช้ชื่อผู้ใช้ที่ตั้งตอนลงระบบ",
                code="bad_login", field="password",
            )
        session = PiSession(host, user, password, link, seen=self._clock())
        session.sudo = self._find_sudo(session)
        self._sessions[session.id] = session
        self.state.set("last_pi", host)
        self.state.set("last_pi_user", user)
        return {"session": session.id, "host": host, "user": user}

    def _find_sudo(self, session: PiSession) -> str:
        if session.user == "root":
            return "root"
        try:
            if session.link.run("sudo -k; sudo -n true")[0] == 0:
                return "free"
            if session.link.run("sudo -k -S -p '' true", session.password.encode() + b"\n")[0] == 0:
                return "password"
        except LinkLost:
            pass
        session.link.close()
        raise StudioError(f"บัญชี {session.user} ไม่มีสิทธิ์ผู้ดูแล", "เข้าด้วยผู้ใช้ root แทน", code="no_sudo", field="user")

    def logout(self, session_id: str) -> dict[str, Any]:
        session = self._sessions.pop(session_id, None)
        if session:
            session.link.close()
        return {"ok": True}

    def session(self, session_id: str) -> PiSession:
        now = self._clock()
        for old in [s for s in self._sessions.values() if now - s.seen > SESSION_IDLE_SECONDS]:
            self.logout(old.id)
        session = self._sessions.get(session_id)
        if session is None:
            raise StudioError("หมดเวลาเข้าสู่ระบบ Pi แล้ว", "ใส่รหัส Pi อีกครั้ง", code="signed_out")
        session.seen = now
        return session

    def _exec(self, session: PiSession, command: str, stdin: bytes = b"", timeout: float = 40) -> tuple[int, bytes]:
        """Run as root. Secrets go through stdin, never in the command."""
        session.seen = self._clock()
        if session.sudo == "free":
            command = f"sudo -n bash -c {shlex.quote(command)}"
        elif session.sudo == "password":
            # -k: always ask, so the first stdin line is always taken by sudo
            command, stdin = f"sudo -k -S -p '' bash -c {shlex.quote(command)}", session.password.encode() + b"\n" + stdin
        return session.link.run(command, stdin, timeout)

    def _reconnect(self, session: PiSession) -> None:
        session.link.close()
        link = self._reach(session.host)
        try:
            self._trust(session.host, link.key)
            if not link.login(session.user, session.password):
                raise StudioError("เข้าสู่ระบบ Pi ใหม่ไม่ได้", "กลับไปใส่รหัสอีกครั้ง", code="signed_out")
        except (StudioError, LinkLost):
            link.close()
            raise
        session.link = link

    # --- work ---

    def run(self, job: Job, session: PiSession, action: str, options: dict[str, str]) -> dict[str, Any]:
        job.hide(session.password, *(v for k, v in options.items() if "password" in k))
        work = {
            "update": self._update, "code_page": self._code_page,
        }[action]
        try:
            return work(job, session, options)
        except LinkLost as exc:
            raise StudioError(f"การเชื่อมต่อกับ {session.host} หลุด", "ตรวจ Wi-Fi แล้วกดลองใหม่", code="unreachable") from exc

    def _script(self, job: Job, session: PiSession, package: dict[str, Path | bytes], start_steps: re.Pattern[str], names: dict[str, str] | None = None) -> tuple[int, list[str]]:
        """Send files, start run.sh detached on the Pi, and follow its log to the end."""
        job.step("send", "ส่งไฟล์ไปที่ Pi")
        job.hint = "ระหว่างนี้ใช้งานคอมได้ตามปกติ แต่อย่าถอดไฟ Pi"
        data = make_package(package)
        job.detail(f"{len(data) / 1e6:.1f} MB" if len(data) >= 1e5 else "ไฟล์ขนาดเล็ก")
        code, output = self._exec(session, 'set -e; umask 077; d=$(mktemp -d /var/tmp/ptc-studio.XXXXXX); tar -xzf - -C "$d"; echo "DIR=$d"', data, timeout=180)
        found = re.search(rb"DIR=(/var/tmp/ptc-studio\.[A-Za-z0-9]+)", output)
        if code != 0 or not found:
            job.log(output.decode("utf-8", "replace"))
            raise StudioError("ส่งไฟล์ไปที่ Pi ไม่สำเร็จ ยังไม่ได้เปลี่ยนอะไร", "ตรวจพื้นที่ว่างบน Pi แล้วลองใหม่", code="send_failed")
        folder = found[1].decode()
        # "mkdir started" makes a repeated start harmless when the first reply was lost.
        start = (
            f"cd {folder} && mkdir started 2>/dev/null && (setsid bash -c "
            "'echo $$ >pid; bash run.sh >log 2>&1 </dev/null; echo $? >exit.new; mv exit.new exit' >/dev/null 2>&1 </dev/null &); echo STARTED"
        )
        try:
            self._exec(session, start)
        except LinkLost:
            self._reconnect_within(session, RECONNECT_SECONDS)
            self._exec(session, start)
        lines: list[str] = []

        def on_line(line: str) -> None:
            lines.append(line)
            job.log(line)
            match = start_steps.match(line)
            if match:
                label = (names or {}).get(match["id"]) if names else match["label"]
                job.step(f"s{len(lines)}", re.sub(r"(ไว้)?(ที่)?\s*/\S+$", "", label or match["label"]))

        exit_code = self._follow(job, session, folder, on_line)
        try:
            self._exec(session, f"rm -rf {folder}")
        except LinkLost:
            pass
        return exit_code, lines

    def _reconnect_within(self, session: PiSession, seconds: float) -> None:
        end = self._clock() + seconds
        while True:
            try:
                return self._reconnect(session)
            except (StudioError, LinkLost) as exc:
                if self._clock() >= end:
                    raise StudioError(
                        f"ต่อกลับไปที่ {session.host} ไม่ได้ แต่งานบน Pi อาจยังทำอยู่หรือเสร็จแล้ว",
                        "อย่าเพิ่งถอดไฟ Pi รอ 5 นาที แล้วเข้าสู่ระบบใหม่เพื่อตรวจเครื่อง", code="link_lost",
                    ) from exc
                self._sleep(2)

    def _follow(self, job: Job, session: PiSession, folder: str, on_line: Callable[[str], None]) -> int:
        offset, partial, usual_hint = 0, b"", job.hint
        while True:
            # Read "exit" before the log: once it is there, the log is complete. "gone": stopped without an ending.
            command = (
                f"cd {folder} || exit 1; e=$(cat exit 2>/dev/null); [ -n \"$e\" ] || [ ! -f pid ] || kill -0 $(cat pid) 2>/dev/null "
                f"|| e=$(cat exit 2>/dev/null || echo gone); tail -c +{offset + 1} log 2>/dev/null; printf '@@EXIT=%s@@' \"$e\""
            )
            try:
                code, output = self._exec(session, command)
            except LinkLost:
                job.hint = "สัญญาณกับ Pi หลุด งานบน Pi ยังเดินต่อ กำลังต่อกลับเข้าไปดู"
                self._reconnect_within(session, RECONNECT_SECONDS)
                job.hint = usual_hint
                continue
            body, _, tail = output.rpartition(b"@@EXIT=")
            ending = tail[:-2].decode("ascii", "replace")
            if code != 0 or ending == "gone":
                raise StudioError("งานบน Pi หยุดกลางทาง อาจเพราะไฟดับหรือ Pi รีสตาร์ต", "กดตรวจเครื่องอีกครั้งก่อนลองใหม่", code="stopped")
            offset += len(body)
            *whole, partial = (partial + body).split(b"\n")
            for line in whole:
                on_line(line.decode("utf-8", "replace").rstrip())
            if ending:
                if partial:
                    on_line(partial.decode("utf-8", "replace"))
                return int(ending)
            self._sleep(1)

    def _web_check(self, job: Job, session: PiSession, seconds: float = 60) -> dict[str, Any]:
        """Does the web page really answer from this PC?"""
        job.step("check", "ตรวจว่าหน้าเว็บเปิดได้จริง")
        end = self._clock() + seconds
        while True:
            result = check_master(f"{session.host}:{APP_PORT}", self.http)
            if result["ok"] or self._clock() >= end:
                return result
            self._sleep(2)

    @staticmethod
    def _reason(lines: list[str]) -> str:
        return next((line for line in reversed(lines) if line.strip() and not line.startswith("==") and not re.fullmatch(r"[A-Z_]+", line)), "")[:200]

    def _update(self, job: Job, session: PiSession, options: dict[str, str]) -> dict[str, Any]:
        root = self.base_dir
        package: dict[str, Path | bytes] = {"app": root / "app", "static": root / "static", "install.sh": root / "setup/update-pi/install.sh"}
        package["run.sh"] = b'exec bash "$(dirname "$0")/install.sh"\n'
        code, lines = self._script(job, session, package, re.compile(r"== (?P<label>.+)(?P<id>)"))
        text = "\n".join(lines)
        if "UPDATE_ROLLED_BACK" in text:
            job.pause()
            return {"outcome": "rolled_back", "reason": self._reason([li for li in lines if "UPDATE_ROLLED_BACK" not in li])}
        if "UPDATE_FAILED_NEEDS_HELP" in text:
            raise StudioError("อัปเดตไม่สำเร็จ และย้อนกลับเองไม่ได้", "อย่าถอดไฟ Pi คัดลอกรายละเอียดด้านล่างส่งให้ผู้ดูแล มีข้อมูลสำรองอยู่บน Pi", code="needs_help")
        if code != 0 or "UPDATE_OK" not in text:
            touched = any("ติดตั้งและเปิดใหม่" in li for li in lines)
            raise StudioError(
                "อัปเดตไม่สำเร็จ" + ("" if touched else " โปรแกรมเดิมบน Pi ยังอยู่ครบ"), self._reason(lines) or "กดลองใหม่", code="update_failed",
            )
        web = self._web_check(job, session)
        return {"outcome": "ok" if web["ok"] else "web_closed", "version": web["version"], "url": self._url(session)}

    def _code_page(self, job: Job, session: PiSession, options: dict[str, str]) -> dict[str, Any]:
        guard = self.base_dir / "setup" / "code-guard"
        if not (guard / "enable.sh").is_file():
            raise StudioError("ชุดหน้าแก้ไขโค้ดยังไม่พร้อมในโปรแกรมนี้", "อัปเดตชุดโปรแกรมบนคอมก่อน", code="not_ready")
        secret = hash_code_password(options["code_password"])
        job.hide(secret)
        run = b'cd "$(dirname "$0")"\nexec 3<secret; rm -f secret\nexec bash code-guard/enable.sh <&3\n'
        code, lines = self._script(job, session, {"code-guard": guard, "secret": secret.encode() + b"\n", "run.sh": run}, re.compile(r"== (?P<label>.+)(?P<id>)"))
        if code != 0 or "CODE_EDIT_ON" not in lines:
            raise StudioError("เปิดหน้าแก้ไขโค้ดไม่สำเร็จ", self._reason(lines) or "อัปเดตโปรแกรมบน Pi ก่อน แล้วลองใหม่", code="code_page_failed")
        web = self._web_check(job, session)
        return {"outcome": "ok" if web["ok"] else "web_closed", "url": self._url(session) + "/code"}

    @staticmethod
    def _url(session: PiSession) -> str:
        return f"http://{session.host}:{APP_PORT}"

    def close(self) -> None:
        for session_id in list(self._sessions):
            self.logout(session_id)
