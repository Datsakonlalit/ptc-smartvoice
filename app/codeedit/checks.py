"""Checks before publishing. Every problem has a file, a line and a plain Thai sentence."""

import ast
import builtins
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import symtable
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any

from app.codeedit import files
from app.codeedit.files import CodeEditSettings
from app.codeedit.store import Changes
from app.web.page import build_page

logger = logging.getLogger(__name__)

REHEARSAL_SECONDS = 150
_REHEARSAL = Path(__file__).with_name("rehearsal.py")
_OPEN = {"(": ")", "[": "]", "{": "}"}
_CLOSE = {v: k for k, v in _OPEN.items()}
_REGEX_KEYWORDS = {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do", "instanceof", "await", "yield"}

Problem = dict[str, Any]


def problem(path: str, line: int, message: str, detail: str = "") -> Problem:
    return {"path": path, "line": line, "message": message, "detail": detail}


def explain_python(error: SyntaxError) -> str:
    text = error.msg or ""
    never_closed = re.match(r"'(.)' was never closed", text)
    if never_closed:
        return f"วงเล็บไม่ครบ เปิด {never_closed[1]} ไว้แต่ไม่ได้ปิด"
    if "unmatched" in text or "does not match opening" in text:
        return "วงเล็บไม่ครบ มีวงเล็บปิดที่ไม่เข้าคู่"
    if "unterminated" in text and "string" in text:
        return "ข้อความไม่ครบ ขาดเครื่องหมายคำพูดปิด"
    if "unindent does not match" in text or "inconsistent use of tabs" in text:
        return "ย่อหน้าไม่ตรงกับบรรทัดอื่น"
    if "unexpected indent" in text:
        return "ย่อหน้าเกินมา ลองลบช่องว่างหน้าบรรทัด"
    if "expected an indented block" in text:
        return "บรรทัดนี้ต้องย่อหน้าเข้าไป"
    if "expected ':'" in text:
        return "ขาดเครื่องหมาย : ท้ายบรรทัด"
    if "forgot a comma" in text:
        return "น่าจะลืมเครื่องหมายจุลภาค (,)"
    return "เขียนผิดรูปแบบ อ่านบรรทัดนี้ไม่ได้"


def check_python(path: str, text: str) -> list[Problem]:
    try:
        tree = ast.parse(text, path)
        compile(tree, path, "exec")
        table = symtable.symtable(text, path, "exec")
    except SyntaxError as exc:
        return [problem(path, exc.lineno or 1, explain_python(exc), exc.msg or "")]
    except ValueError as exc:
        return [problem(path, 1, "ไฟล์มีตัวอักษรที่ใช้ไม่ได้", str(exc))]
    return [
        problem(path, line, f"ไม่รู้จักชื่อ {name} อาจพิมพ์ผิดหรือถูกลบไปแล้ว")
        for name, line in _unknown_names(tree, table)
    ]


def _unknown_names(tree: ast.Module, table: symtable.SymbolTable) -> list[tuple[str, int]]:
    """Global names that are used but never defined. Import checks do not run function bodies, so they miss these."""
    if any(isinstance(n, ast.ImportFrom) and n.names[0].name == "*" for n in ast.walk(tree)):
        return []
    known = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__path__"}
    used: set[str] = set()

    def visit(scope: symtable.SymbolTable) -> None:
        for symbol in scope.get_symbols():
            top = scope.get_type() == "module" or str(scope.get_type()).endswith("MODULE")
            is_global = top or symbol.is_global()
            if is_global and (symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()):
                known.add(symbol.get_name())
            if is_global and symbol.is_referenced():
                used.add(symbol.get_name())
        for child in scope.get_children():
            visit(child)

    visit(table)
    missing = used - known
    lines: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in missing:
            lines[node.id] = min(node.lineno, lines.get(node.id, node.lineno))
    return sorted(lines.items(), key=lambda item: item[1])


def check_brackets(path: str, text: str, language: str) -> list[Problem]:
    """Brackets, quotes and comments of JavaScript ("js") or CSS ("css")."""
    stack: list[tuple[str, int]] = []
    line, i, previous = 1, 0, ""
    size = len(text)
    while i < size:
        ch = text[i]
        two = text[i:i + 2]
        if ch == "\n":
            line += 1
        elif two == "/*":
            end = text.find("*/", i + 2)
            if end < 0:
                return [problem(path, line, "เปิดหมายเหตุ /* ไว้แต่ไม่ได้ปิดด้วย */")]
            line += text.count("\n", i, end)
            i = end + 2
            continue
        elif two == "//" and language == "js":
            end = text.find("\n", i)
            i = size if end < 0 else end
            continue
        elif ch in "\"'":
            end = _string_end(text, i)
            if end < 0:
                return [problem(path, line, "ข้อความไม่ครบ ขาดเครื่องหมายคำพูดปิด")]
            line += text.count("\n", i, end)
            i, previous = end, '"'
            continue
        elif ch == "`" and language == "js" or ch == "}" and stack and stack[-1][0] == "${":
            started = line if ch == "`" else stack.pop()[1]
            i, line, state = _template_end(text, i + 1, line)
            if state == "open":
                return [problem(path, started, "ข้อความไม่ครบ ขาดเครื่องหมาย ` ปิด")]
            if state == "expression":
                stack.append(("${", started))
            previous = "(" if state == "expression" else '"'
            continue
        elif ch == "/" and language == "js" and _regex_can_start(previous):
            end = _regex_end(text, i)
            if end > 0:
                i, previous = end, '"'
                continue
            previous = "/"
        elif ch in _OPEN:
            stack.append((ch, line))
            previous = ch
        elif ch in _CLOSE:
            if not stack or stack[-1][0] != _CLOSE[ch]:
                hint = f" (เปิด {stack[-1][0]} ไว้ที่บรรทัด {stack[-1][1]})" if stack else ""
                return [problem(path, line, f"วงเล็บไม่ครบ มี {ch} ที่ไม่เข้าคู่{hint}")]
            stack.pop()
            previous = ch
        elif ch.isalnum() or ch in "_$":
            end = i
            while end < size and (text[end].isalnum() or text[end] in "_$"):
                end += 1
            i, previous = end, text[i:end]
            continue
        elif not ch.isspace():
            previous = ch
        i += 1
    if stack:
        mark, opened = stack[-1]
        return [problem(path, opened, f"วงเล็บไม่ครบ เปิด {mark} ไว้แต่ไม่ได้ปิด")]
    return []


def _string_end(text: str, start: int) -> int:
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == text[start]:
            return i + 1
        elif text[i] == "\n":
            return -1
        else:
            i += 1
    return -1


def _template_end(text: str, i: int, line: int) -> tuple[int, int, str]:
    """Scan a template literal: (position, line, "closed" | "expression" | "open")."""
    while i < len(text):
        if text[i] == "\\":
            line += text[i + 1:i + 2] == "\n"
            i += 2
            continue
        if text[i] == "`":
            return i + 1, line, "closed"
        if text.startswith("${", i):
            return i + 2, line, "expression"
        line += text[i] == "\n"
        i += 1
    return i, line, "open"


def _regex_can_start(previous: str) -> bool:
    return previous in _REGEX_KEYWORDS or not (previous and (previous[-1].isalnum() or previous[-1] in "_$)]}\""))


def _regex_end(text: str, start: int) -> int:
    i, in_class = start + 1, False
    while i < len(text) and text[i] != "\n":
        if text[i] == "\\":
            i += 1
        elif text[i] == "[":
            in_class = True
        elif text[i] == "]":
            in_class = False
        elif text[i] == "/" and not in_class:
            return i + 1
        i += 1
    return -1


def check_file(path: str, text: str) -> list[Problem]:
    suffix = Path(path).suffix
    if suffix == ".py":
        return check_python(path, text)
    if suffix in (".js", ".css"):
        return check_brackets(path, text, suffix[1:])
    if suffix == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return [problem(path, exc.lineno, "เขียนผิดรูปแบบ JSON ตรวจจุลภาค วงเล็บ และเครื่องหมายคำพูด", exc.msg)]
    if suffix in (".svg", ".xml"):
        try:
            ElementTree.fromstring(text)
        except ElementTree.ParseError as exc:
            return [problem(path, exc.position[0], "เปิดและปิดแท็กไม่ครบ", str(exc))]
    if path == "static/login.html" and not ("/api/auth/login" in text and 'type="password"' in text):
        return [problem(path, 1, "ช่องรหัสผ่านหรือคำสั่งเข้าสู่ระบบหายไป จะเข้าสู่ระบบจากหน้านี้ไม่ได้")]
    return []


def _stage(settings: CodeEditSettings, changes: Changes) -> Path:
    """Copy the program with the changes applied into a throwaway folder."""
    stage = settings.data_dir / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, mode=0o700)
    for folder in ("app", "static"):
        shutil.copytree(settings.root / folder, stage / folder)
    for path, data in changes.items():
        if path.split("/")[0] not in ("app", "static"):
            continue
        target = stage / path
        if data is None:
            target.unlink(missing_ok=True)
        else:
            target.write_bytes(data)
    return stage


def _check_pages(stage: Path, changes: Changes) -> list[Problem]:
    try:
        page = build_page(stage / "static" / "index.html")
    except FileNotFoundError as exc:
        name = Path(str(exc.filename)).name
        return [problem("static/index.html", _line_with(stage, name), f"หน้าเว็บเรียกไฟล์ {name} แต่ไม่มีไฟล์นี้")]
    except (OSError, ValueError) as exc:
        return [problem("static/index.html", 1, "ประกอบหน้าเว็บไม่ได้", str(exc))]
    if b"<!--#include" in page:
        return [problem("static/index.html", 1, "บรรทัด include เขียนผิดรูปแบบ ต้องอยู่ต้นบรรทัดและมีบรรทัดเดียว")]
    unused = [
        problem(path, 1, "ไฟล์ใหม่นี้ยังไม่ถูกเรียกใช้ ต้องเพิ่มบรรทัด include ใน static/index.html")
        for path, data in changes.items()
        if path.startswith("static/dashboard/") and data and data.strip() and files.to_text(data).encode() not in page.replace(b"\r\n", b"\n")
    ]
    return unused


def _line_with(stage: Path, name: str) -> int:
    lines = (stage / "static" / "index.html").read_text("utf-8", "replace").splitlines()
    return next((i for i, line in enumerate(lines, 1) if name in line), 1)


def _rehearsal_env(stage: Path) -> dict[str, str]:
    """No secrets from the real service, and nothing that points at its data."""
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "TZ", "PATHEXT", "COMSPEC", "APPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    return env | {"HOME": str(stage), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def rehearse(stage: Path) -> list[Problem]:
    """Start the staged copy in a separate process and let it make one simulated announcement."""
    process = subprocess.Popen(
        [sys.executable, str(_REHEARSAL), str(stage)],
        cwd=stage, env=_rehearsal_env(stage), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", start_new_session=os.name == "posix",
    )
    try:
        output, errors = process.communicate(timeout=REHEARSAL_SECONDS)
    except subprocess.TimeoutExpired:
        _kill(process)
        return [problem("", 0, f"ลองเปิดโปรแกรมแล้วค้างเกิน {REHEARSAL_SECONDS} วินาที")]
    last = output.strip().rsplit("\n", 1)[-1]
    if last.startswith("RESULT "):
        return [problem(p["path"], p["line"], p["message"], p["detail"]) for p in json.loads(last[7:])]
    logger.warning("Rehearsal ended without a result (%s): %s", process.returncode, errors[-1500:])
    return [problem("", 0, "ลองเปิดโปรแกรมแล้วปิดตัวเอง", errors.strip()[-300:])]


def _kill(process: subprocess.Popen[str]) -> None:
    if os.name == "posix":
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.communicate()


def check_changes(settings: CodeEditSettings, changes: Changes) -> list[Problem]:
    """All problems of a change set. An empty list means it may be published."""
    found: list[Problem] = []
    for path, data in changes.items():
        if data is not None:
            live = files.read_live(settings, path)
            # A file that was already like this and works must not block other changes.
            known = {p["message"] for p in check_file(path, files.to_text(live))} if live is not None else set()
            found += [p for p in check_file(path, files.to_text(data)) if p["message"] not in known]
    if found:
        return found
    touches_app = any(p.startswith("app/") for p in changes)
    if not touches_app and not any(p.startswith("static/") for p in changes):
        return []
    stage = _stage(settings, changes)
    try:
        return _check_pages(stage, changes) or (rehearse(stage) if touches_app else [])
    finally:
        shutil.rmtree(stage, ignore_errors=True)
