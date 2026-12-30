"""Runs as its own process: python rehearsal.py <staged copy>.

Starts the staged program with a throwaway database and simulated hardware, signs in, reads the daily pages,
then lets the scheduler make one announcement to a pretend board. Prints "RESULT <json list of problems>".
"""

import ast
import asyncio
import importlib
import json
import logging
import os
import sys
import time
import traceback
import types
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PASSWORD = "rehearsal-only"
NODE_TOKEN = "rehearsal-node-token"
FROM_INTERNET = {"x-forwarded-for": "203.0.113.9", "x-forwarded-proto": "https"}


def be_polite() -> None:
    """An announcement may be playing: use spare CPU only, and be the first to go when memory runs out."""
    if os.name == "posix":
        os.nice(15)
        try:
            Path("/proc/self/oom_score_adj").write_text("1000")
        except OSError:
            pass


def explain(exc: BaseException, stage: Path) -> dict[str, Any]:
    path, line = "", 0
    for frame in traceback.extract_tb(exc.__traceback__):
        try:
            rel = Path(frame.filename).resolve().relative_to(stage)
        except ValueError:
            continue
        if rel.parts[0] == "app" and rel.parts[:2] != ("app", "codeedit"):
            path, line = rel.as_posix(), frame.lineno or 0
    if isinstance(exc, SyntaxError) and exc.filename:
        path, line = Path(exc.filename).resolve().relative_to(stage).as_posix(), exc.lineno or 1
    kind, text = type(exc).__name__, str(exc)
    message = f"เปิดโปรแกรมแล้วเกิดข้อผิดพลาด ({kind})"
    if isinstance(exc, ModuleNotFoundError):
        message = f"ไม่พบโมดูล {exc.name} ในเครื่องนี้"
    elif isinstance(exc, ImportError):
        message = "เรียกใช้สิ่งที่ไม่มีอยู่ในไฟล์อื่น อาจถูกลบหรือเปลี่ยนชื่อ"
    elif isinstance(exc, NameError):
        message = f"ไม่รู้จักชื่อ {getattr(exc, 'name', '') or ''} อาจพิมพ์ผิดหรือถูกลบไปแล้ว"
    elif isinstance(exc, AttributeError):
        message = f"เรียกใช้ {getattr(exc, 'name', '') or ''} ที่ไม่มีอยู่ อาจพิมพ์ผิดหรือถูกลบไปแล้ว"
    return {"path": path, "line": line, "message": message, "detail": f"{kind}: {text}"[:300]}


def trouble(message: str, detail: str = "", path: str = "", line: int = 0) -> dict[str, Any]:
    return {"path": path, "line": line, "message": message, "detail": detail[:300]}


def missing_attributes(stage: Path) -> list[dict[str, Any]]:
    """Uses such as database.some_name where some_name no longer exists in that module."""
    found = []
    for name, module in sorted(sys.modules.items()):
        if not name.startswith("app.") or name.startswith("app.codeedit") or not getattr(module, "__file__", None):
            continue
        source = Path(str(module.__file__))
        for node in ast.walk(ast.parse(source.read_text("utf-8-sig"))):
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and isinstance(node.ctx, ast.Load)):
                continue
            target = module.__dict__.get(node.value.id)
            if not isinstance(target, types.ModuleType) or not target.__name__.startswith("app."):
                continue
            if not hasattr(target, node.attr):
                rel = source.resolve().relative_to(stage).as_posix()
                found.append(trouble(f"เรียกใช้ {node.value.id}.{node.attr} ที่ไม่มีอยู่ อาจพิมพ์ผิดหรือถูกลบไปแล้ว", path=rel, line=node.lineno))
    return found


def load_program(stage: Path) -> Any:
    sys.path[0] = str(stage)
    data = stage / "data"
    data.mkdir()
    config = importlib.import_module("app.core.config")
    # The Pi config points at the real database and the real relay: replace both before anything else loads.
    config.SIMULATION = True
    config.LOCAL_DATA_DIR = data
    config.DB_PATH = data / "pa_schedule.db"
    config.AUDIO_CACHE_DIR = data / "audio_cache"
    config.AUDIO_CACHE_DIR.mkdir()
    os.environ.update({
        "NODE_ROLE": "master", "DISPATCH_ONLY": "true", "NODE_TOKEN": NODE_TOKEN, "SESSION_SECRET": "rehearsal",
        "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": PASSWORD, "PA_API_KEY": "rehearsal-key",
    })
    return importlib.import_module("app.api.main")


def stay_offline(main: Any) -> None:
    """Skip the start-up jobs that use the internet or make sound files."""
    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    for module, name, replacement in (
        (main.preset_pregen, "reconcile_presets_on_startup", nothing),
        (main, "_run_safe_world_time_sync_once", nothing),
    ):
        setattr(module, name, replacement)


class PretendBoard:
    def __init__(self) -> None:
        self.orders: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.orders.append(message)

    async def close(self, code: int = 1000) -> None:
        return None


async def check_web(main: Any, probe: Any) -> list[dict[str, Any]]:
    login = json.dumps({"username": "admin", "password": PASSWORD}).encode()
    status, headers, _ = await probe.call(main.app, "POST", "/api/auth/login", {"content-type": "application/json"}, login)
    if status != 200 or "set-cookie" not in headers:
        return [trouble("เข้าสู่ระบบไม่ได้ หลังแก้แล้วจะไม่มีใครเข้าหน้าควบคุมได้", f"HTTP {status}")]
    cookie = headers["set-cookie"].split(";")[0]
    found = [trouble("หน้านี้เปิดไม่ได้หลังแก้", path) for path in await probe.broken_paths(main.app, cookie)]
    for path in ("/api/schedules", "/api/code/files"):
        status, _, _ = await probe.call(main.app, "GET", path, FROM_INTERNET)
        if status != 401:
            found.append(trouble("ระบบล็อกอินหลุด คนนอกจะเข้ามาสั่งงานได้", f"{path} -> HTTP {status}"))
    status, _, _ = await probe.call(main.app, "GET", "/api/code/state", {"cookie": cookie, "x-code-edit": "1"})
    if status != 200:
        found.append(trouble("หน้าแก้ไขโค้ดจะหายไป แล้วจะแก้กลับจากเว็บไม่ได้", f"HTTP {status}"))
    return found


async def check_announcement(main: Any, probe: Any, stage: Path) -> list[dict[str, Any]]:
    """A schedule three seconds from now must reach a board, and the board must be able to fetch the sound."""
    database, engine = main.database, main.scheduler_engine.get_scheduler_engine()
    connection = database.get_db_connection()
    connection.execute("DELETE FROM holidays")
    connection.commit()
    connection.close()
    database.invalidate_db_caches(None)
    engine.prewarm_seconds = 2.0
    board = PretendBoard()
    await main.get_node_hub().connect("rehearsal-board", board)
    database.create_schedule(
        title="rehearsal", message="ทดสอบ", scheduled_time=datetime.now() + timedelta(seconds=3), audio_duration=1.0,
        audio_path=str(stage / "static" / "chime_intro.wav"), is_ready=1, skip_guard=True,
    )
    started = time.monotonic()
    # A slow Pi gets 40 seconds, but there is no point in waiting once the scheduler reports errors.
    while time.monotonic() - started < (12 if ErrorLog.last else 40):
        order = next((m for m in board.orders if m.get("cmd") == "play_now"), None)
        if order:
            status, _, sound = await probe.call(main.app, "GET", order["audio_url"], {"x-node-token": NODE_TOKEN})
            if status == 200 and sound[:4] == b"RIFF":
                return []
            return [trouble("บอร์ดโหลดไฟล์เสียงประกาศไม่ได้หลังแก้", f"HTTP {status}")]
        await asyncio.sleep(0.2)
    return [trouble("ลองตั้งเวลาประกาศแล้วไม่มีเสียงออก ระบบประกาศจะหยุดทำงาน", ErrorLog.last)]


class ErrorLog(logging.Handler):
    """Keeps the last error: the scheduler logs its own crashes instead of raising them."""

    last = ""

    def emit(self, record: logging.LogRecord) -> None:
        ErrorLog.last = record.getMessage()


async def run(main: Any, stage: Path) -> list[dict[str, Any]]:
    probe = importlib.import_module("app.codeedit.probe")
    stay_offline(main)
    async with main.app.router.lifespan_context(main.app):
        return await check_web(main, probe) or await check_announcement(main, probe, stage)


def rehearse(stage: Path) -> list[dict[str, Any]]:
    try:
        main = load_program(stage)
        logging.getLogger().addHandler(ErrorLog(logging.ERROR))
        return missing_attributes(stage) or asyncio.run(run(main, stage))
    except Exception as exc:
        traceback.print_exc()
        return [explain(exc, stage)]


if __name__ == "__main__":
    be_polite()
    result = rehearse(Path(sys.argv[1]).resolve())
    print("\nRESULT " + json.dumps(result), flush=True)
    # Threads of the program must not keep this process alive.
    os._exit(0)
