"""Which files the page may touch, and how they are read and written."""

import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from app.codeedit.labels import describe, group_order

MAX_BYTES = 1024 * 1024
TEXT_SUFFIXES = {
    ".py", ".js", ".css", ".html", ".json", ".md", ".txt", ".sh", ".svg",
    ".c", ".cpp", ".h", ".ini", ".xml", ".yml", ".yaml", ".toml",
}
# The page must stay able to repair a mistake, so it can never change itself.
PROTECTED = (("app", "codeedit"), ("static", "code"), ("setup",), ("tools", "code_server.py"))
# Everything that can be changed on a computer that holds the project.
PC_FOLDERS = ("app", "static", "firmware/esp32c3_pa_node/src", "desktop-rust/dist", "tools", "docs")
SKIPPED_DIRS = {"__pycache__", "node_modules"}
_SEGMENT = re.compile(r"\w(?:[\w. -]*[\w-])?")
_WINDOWS_DEVICES = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.IGNORECASE)


@dataclass
class CodeEditSettings:
    root: Path
    data_dir: Path
    folders: tuple[str, ...]
    mode: Literal["pi", "pc"]
    busy_reason: Callable[[], str | None]
    restart: Callable[[], None] | None = None
    # Used in "pi" mode only.
    guard_ready: Callable[[], bool] = lambda: False
    password_hash: Callable[[], str] = lambda: ""
    is_login_password: Callable[[str], bool] = lambda _password: False
    # audit(actor, action, target, status, details)
    audit: Callable[[str, str, str, str, str], None] = lambda *_args: None
    db_path: Path | None = None


class CodeEditError(Exception):
    """A refusal that is shown to the user as it is."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_python(path: str) -> bool:
    return path.endswith(".py")


def _is_protected(parts: tuple[str, ...]) -> bool:
    lowered = tuple(p.lower() for p in parts)
    return any(lowered[: len(prefix)] == prefix for prefix in PROTECTED)


def locate(settings: CodeEditSettings, rel: str) -> Path:
    """Return the real path of an editable file (it may not exist yet), or refuse."""
    parts = tuple(rel.split("/"))
    for part in parts:
        if not _SEGMENT.fullmatch(part) or _WINDOWS_DEVICES.fullmatch(part):
            raise CodeEditError("ชื่อไฟล์นี้ใช้ไม่ได้", 403)
    if SKIPPED_DIRS & set(parts):
        raise CodeEditError("โฟลเดอร์นี้แก้จากหน้านี้ไม่ได้", 403)
    if _is_protected(parts):
        raise CodeEditError("ไฟล์นี้เป็นส่วนของหน้าแก้ไขโค้ดเอง จึงแก้จากหน้านี้ไม่ได้", 403)
    folder = next((f for f in settings.folders if parts[: len(f.split("/"))] == tuple(f.split("/"))), None)
    if folder is None or len(parts) <= len(folder.split("/")):
        raise CodeEditError("ไฟล์นี้อยู่นอกโฟลเดอร์ที่แก้ได้", 403)
    if Path(parts[-1]).suffix not in TEXT_SUFFIXES:
        raise CodeEditError("แก้ได้เฉพาะไฟล์ข้อความ เช่น .py .js .css .html", 403)
    # Comparing with the resolved path refuses symlinks, junctions and other spellings of a name.
    expected = settings.root.resolve().joinpath(*parts)
    if expected.resolve() != expected or str(expected.resolve()) != str(expected):
        raise CodeEditError("ไฟล์นี้เป็นทางลัดไปที่อื่น จึงแก้ไม่ได้", 403)
    if not expected.parent.is_dir() or (expected.exists() and not expected.is_file()):
        raise CodeEditError("ไม่พบโฟลเดอร์ของไฟล์นี้", 404)
    return expected


def read_live(settings: CodeEditSettings, rel: str) -> bytes | None:
    """Current bytes of a file, or None when it does not exist."""
    path = locate(settings, rel)
    if not path.exists():
        return None
    if path.stat().st_size > MAX_BYTES:
        raise CodeEditError("ไฟล์ใหญ่เกิน 1 MB แก้จากหน้านี้ไม่ได้", 413)
    return path.read_bytes()


def to_text(raw: bytes) -> str:
    """Text as the editor sees it: no BOM, only \\n."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CodeEditError("ไฟล์นี้ไม่ใช่ข้อความ UTF-8 จึงแก้ไม่ได้", 415) from exc
    return text.replace("\r\n", "\n")


def to_bytes(text: str, live: bytes | None) -> bytes:
    """Editor text back to bytes, keeping the line endings and BOM of the live file."""
    data = text.replace("\r\n", "\n").encode("utf-8")
    if live is None:
        return data
    if live.count(b"\r\n") * 2 > live.count(b"\n"):
        data = data.replace(b"\n", b"\r\n")
    return b"\xef\xbb\xbf" + data if live.startswith(b"\xef\xbb\xbf") else data


def patiently(action: Callable[[], Any]) -> None:
    """Windows refuses to replace or delete a file while another request is reading it."""
    for _ in range(20):
        try:
            return action()
        except PermissionError:
            time.sleep(0.05)
    action()


def write_atomic(path: Path, data: bytes, mode: int | None = None) -> None:
    """Replace a file so that a power cut leaves either the old or the new content."""
    tmp = path.with_name(f".{path.name}.new")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    if mode is not None:
        os.chmod(tmp, mode)
    patiently(lambda: os.replace(tmp, path))
    if os.name == "posix":
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def list_files(settings: CodeEditSettings) -> list[dict[str, Any]]:
    """Every editable file with its Thai group and description."""
    root = settings.root.resolve()
    found = []
    for folder in settings.folders:
        for base, dirs, names in os.walk(root / folder):
            here = Path(base).relative_to(root)
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith(".") and d not in SKIPPED_DIRS and not _is_protected((*here.parts, d))
            )
            for name in sorted(names):
                rel = (here / name).as_posix()
                try:
                    size = locate(settings, rel).stat().st_size
                except (CodeEditError, OSError):
                    continue
                if size <= MAX_BYTES:
                    group, label = describe(rel)
                    found.append({"path": rel, "name": name, "size": size, "group": group, "label": label})
    return sorted(found, key=lambda f: (group_order(f["path"]), f["path"]))


def search(settings: CodeEditSettings, query: str, limit: int = 200) -> list[dict[str, Any]]:
    """Lines that contain the query, ignoring case."""
    needle = query.casefold()
    hits: list[dict[str, Any]] = []
    for item in list_files(settings):
        try:
            text = to_text(read_live(settings, item["path"]) or b"")
        except CodeEditError:
            continue
        for number, line in enumerate(text.split("\n"), 1):
            at = line.casefold().find(needle)
            if at >= 0:
                start = max(0, at - 30)
                text_near = ("..." if start else "") + line[start:at + 120].strip()
                hits.append({"path": item["path"], "line": number, "text": text_near})
                if len(hits) >= limit:
                    return hits
    return hits


def tree_signature(settings: CodeEditSettings) -> str:
    """Changes whenever any file of the program changes, so an old check result is never reused."""
    digest = hashlib.sha256()
    for folder in settings.folders:
        for base, dirs, names in os.walk(settings.root / folder):
            dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS and not d.startswith("."))
            for name in sorted(names):
                try:
                    stat = os.stat(os.path.join(base, name))
                except OSError:
                    continue
                digest.update(f"{base}/{name}:{stat.st_size}:{stat.st_mtime_ns}\n".encode("utf-8", "replace"))
    return digest.hexdigest()
