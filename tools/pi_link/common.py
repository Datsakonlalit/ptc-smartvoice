"""Shared pieces: errors with a fix, address checks, small HTTP client, saved settings."""

import ipaddress
import json
import re
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROTECTED_ADDRESSES = {"192.168.100.254"}
HttpJson = Callable[..., tuple[int, dict[str, Any]]]


class StudioError(Exception):
    """A problem the user can act on. `message` says what happened, `hint` says what to do next."""

    def __init__(self, message: str, hint: str = "", code: str = "error", field: str = "", data: dict[str, Any] | None = None):
        super().__init__(message)
        self.message, self.hint, self.code, self.field, self.data = message, hint, code, field, data or {}

    def as_dict(self) -> dict[str, Any]:
        return {"message": self.message, "hint": self.hint, "code": self.code, "field": self.field, **self.data}


def protected_error(address: str) -> StudioError:
    return StudioError(
        f"{address} เป็นเครื่องที่ห้ามแก้ไข",
        "โปรแกรมนี้จะไม่เชื่อมต่อเครื่องนี้ กรุณาใช้ที่อยู่อื่น",
        code="protected",
        field="host",
    )


def split_address(raw: str) -> tuple[str, int | None, bool]:
    """'https://a.ts.net/x' -> ('a.ts.net', None, True); '10.0.0.5:8000' -> ('10.0.0.5', 8000, False)."""
    match = re.fullmatch(r"(?:(https?|wss?)://)?([A-Za-z0-9.-]{1,253})(?::(\d{1,5}))?(?:/.*)?", raw.strip(), re.IGNORECASE)
    if not match:
        raise StudioError("ที่อยู่ไม่ถูกต้อง", "ตัวอย่างที่ถูกต้อง: 192.168.1.50", code="bad_address", field="host")
    port = int(match[3]) if match[3] else None
    if port is not None and not 1 <= port <= 65535:
        raise StudioError("เลขพอร์ตไม่ถูกต้อง", "ปกติใช้ 8000", code="bad_address", field="host")
    return match[2].lower().rstrip("."), port, (match[1] or "").lower() in ("https", "wss")


def check_host(raw: str) -> str:
    """Return a clean host name or IP. Refuses the protected machine, also behind a name or an odd IP spelling."""
    host = split_address(raw)[0]
    try:
        address = str(ipaddress.IPv4Address(host))
    except ValueError:
        try:
            address = socket.gethostbyname(host)
        except OSError as exc:
            raise StudioError(f"ไม่พบเครื่องชื่อ {host}", "ตรวจตัวสะกด หรือใช้เลข IP แทน", code="bad_address", field="host") from exc
    if address in PROTECTED_ADDRESSES:
        raise protected_error(address)
    return host


def parse_master(raw: str) -> tuple[str, int]:
    """Host and port of a master. Internet addresses (https or *.ts.net) use 443, the rest 8000."""
    _, port, tls = split_address(raw)
    host = check_host(raw)
    return host, port or (443 if tls or host.endswith(".ts.net") else 8000)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def http_json(method: str, host: str, port: int, path: str, body: dict[str, Any] | None = None, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
    """One JSON request. Status 0 means the machine could not be reached."""
    url = f"{'https' if port == 443 else 'http'}://{host}:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with _opener.open(request, timeout=timeout) as reply:
            status, raw = reply.status, reply.read(200_000)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(20_000)
    except (OSError, ValueError):
        return 0, {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def check_master(raw: str, http: HttpJson = http_json) -> dict[str, Any]:
    """Is our program answering at this address?"""
    host, port = parse_master(raw)
    status, reply = http("GET", host, port, "/api/health", timeout=4.0)
    services = reply.get("services")
    program = services.get("fastapi") if isinstance(services, dict) else None
    result = {"host": host, "port": port, "ok": False, "version": "", "message": "", "hint": ""}
    if status == 0:
        result |= {"message": f"ยังติดต่อ {host} ไม่ได้", "hint": "ตรวจว่า Pi เปิดอยู่ และคอมต่อ Wi-Fi วงเดียวกับ Pi"}
    elif not isinstance(program, dict):
        result |= {"message": f"มีเครื่องตอบที่ {host} แต่ไม่ใช่เครื่องแม่ของเรา", "hint": "ตรวจเลขที่อยู่อีกครั้ง"}
    else:
        result |= {"ok": True, "version": str(program.get("version") or ""), "message": "พบเครื่องแม่แล้ว"}
    return result


class StateStore:
    """Small things worth remembering between runs. Never passwords or tokens. path=None keeps it in memory."""

    def __init__(self, path: Path | None):
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {}
        if path and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                self._data = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError):
                pass

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value
            if self._path:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                part = self._path.with_suffix(".part")
                part.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
                part.replace(self._path)

