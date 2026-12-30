"""Everything that ties the code page to the real server on the Pi. app/api/main.py only uses this file."""

import asyncio
import logging
import os
import signal
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.api import security
from app.codeedit import probe
from app.codeedit.files import CodeEditSettings
from app.codeedit.routes import build_router, page_response
from app.codeedit.store import Store
from app.core import config
from app.db import database

logger = logging.getLogger(__name__)

# The empty page may be opened without a login: it signs in by itself, so a broken login page locks nobody out.
PUBLIC_PATHS = {"/code"}
SERVICE = "ptc-smartvoice-master"
GUARD_FILES = (
    Path("/usr/local/lib/ptc-code-guard/guard.py"),
    Path(f"/etc/systemd/system/{SERVICE}.service.d/code-guard.conf"),
)
QUIET_BEFORE_ANNOUNCEMENT = timedelta(minutes=3)
HEALTHY_SECONDS = 20.0
GIVE_UP_SECONDS = 45.0

_background: set[asyncio.Task[None]] = set()


def _env(name: str) -> str:
    return os.environ.get(name) or config._parse_dotenv_file(config.BASE_DIR / ".env").get(name, "")


def _is_login_password(password: str) -> bool:
    cfg = config.load_runtime_config()
    return security.verify_admin_credentials(cfg["admin_username"], password, cfg)


def guard_ready() -> bool:
    return all(path.is_file() for path in GUARD_FILES)


def restart_service() -> None:
    try:
        subprocess.Popen(["systemctl", "--no-block", "restart", SERVICE])
    except OSError:
        # systemd starts the program again by itself (Restart=always).
        os.kill(os.getpid(), signal.SIGTERM)


async def authorize(request: Request) -> None:
    """An admin session is required even where the dashboard itself accepts an API key or needs no login."""
    cfg = config.load_runtime_config()
    cookie = request.cookies.get(security.SESSION_COOKIE_NAME)
    session = security.verify_session_cookie(cookie, security.get_session_secret(cfg))
    if not session:
        raise HTTPException(401, "กรุณาเข้าสู่ระบบก่อน")
    request.state.code_user = session["u"]


def build_settings(busy_reason: Callable[[], str | None]) -> CodeEditSettings:
    return CodeEditSettings(
        root=config.BASE_DIR,
        data_dir=config.DB_PATH.parent / "code-edit",
        folders=("app", "static"),
        mode="pi",
        busy_reason=busy_reason,
        restart=restart_service,
        guard_ready=guard_ready,
        password_hash=lambda: _env("CODE_EDIT_PASSWORD_HASH").strip(),
        is_login_password=_is_login_password,
        audit=lambda actor, action, target, status, details: database.log_audit(actor, action, target, status, details),
        db_path=config.DB_PATH,
    )


def upcoming_announcement(calendar: Callable[..., list[dict[str, Any]]], now: datetime | None = None) -> str | None:
    """Reason to wait when an announcement starts within three minutes."""
    current = now or datetime.now()
    until = current + QUIET_BEFORE_ANNOUNCEMENT
    active = database.get_active_schedule_profile()
    for event in calendar(start_date=current.date().isoformat(), end_date=until.date().isoformat()):
        if not event["enabled"] or event["is_suspended"] or event["profile_name"] != active:
            continue
        start = datetime.fromisoformat(f"{event['date']}T{event['estimated_actual_start_time']}")
        if current <= start <= until:
            return f"ใกล้เวลาประกาศ {start:%H:%M} น. กรุณารอให้ประกาศจบก่อน ระบบจะได้ไม่พลาดประกาศ"
    return None


def busy_check(ensure_idle: Callable[[], None], calendar: Callable[..., list[dict[str, Any]]]) -> Callable[[], str | None]:
    def reason() -> str | None:
        try:
            ensure_idle()
        except HTTPException:
            return "กำลังเตรียมหรือกำลังประกาศอยู่ กรุณารอให้จบก่อน"
        return upcoming_announcement(calendar)

    return reason


def build(busy_reason: Callable[[], str | None]) -> APIRouter:
    router = APIRouter()
    router.include_router(build_router(build_settings(busy_reason), authorize))

    @router.get("/code", response_class=HTMLResponse, include_in_schema=False)
    async def code_page() -> HTMLResponse:
        return page_response()

    return router


# ---- after a restart: is the new version good? ----


class _SchedulerErrors(logging.Handler):
    """The scheduler logs its own crashes and carries on, so they are only visible in the log."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.last = ""

    def emit(self, record: logging.LogRecord) -> None:
        self.last = record.getMessage()


async def _whats_wrong(app: Any, errors: _SchedulerErrors) -> str:
    cfg = config.load_runtime_config()
    session = security.create_session_cookie("code-check", security.get_session_secret(cfg), ttl_seconds=60)
    broken = await probe.broken_paths(app, f"{security.SESSION_COOKIE_NAME}={session}")
    if broken:
        return f"หน้าเว็บบางส่วนไม่ทำงาน: {', '.join(broken)[:300]}"
    if errors.last:
        return f"ระบบตารางประกาศขัดข้อง: {errors.last[:300]}"
    return ""


async def confirm_when_healthy(app: Any, store: Store, restart: Callable[[], None]) -> None:
    """Clear the pending marker after 20 healthy seconds; otherwise restart, and the guard puts the old version back."""
    marker = store.pending()
    if marker is None or marker.get("state") != "restarting":
        await asyncio.to_thread(store.recover_interrupted)
        return
    errors = _SchedulerErrors()
    scheduler_log = logging.getLogger("OrangePiPA.Scheduler")
    scheduler_log.addHandler(errors)
    started = time.monotonic()
    healthy_since: float | None = None
    try:
        while True:
            await asyncio.sleep(2)
            wrong = await _whats_wrong(app, errors)
            errors.last = ""
            now = time.monotonic()
            healthy_since = None if wrong else healthy_since or now
            if (store.pending() or {}).get("version") != marker["version"]:
                return  # the guard already rolled this version back
            if healthy_since and now - healthy_since >= HEALTHY_SECONDS:
                await asyncio.to_thread(store.finish, str(marker["version"]))
                database.log_audit("code_page", "CODE_CONFIRMED", str(marker["version"]), "SUCCESS", "healthy")
                return
            if wrong and now - started >= GIVE_UP_SECONDS:
                logger.error("New version is not healthy: %s", wrong)
                await asyncio.to_thread(store.note_failure, wrong)
                restart()
                return
    finally:
        scheduler_log.removeHandler(errors)


def start_confirmation(app: Any) -> None:
    """Called once while the server starts. Problems here must never stop the server."""
    async def guarded() -> None:
        try:
            await confirm_when_healthy(app, Store(build_settings(lambda: None)), restart_service)
        except Exception:
            logger.exception("Could not confirm the new version")

    task = asyncio.create_task(guarded())
    _background.add(task)
    task.add_done_callback(_background.discard)
