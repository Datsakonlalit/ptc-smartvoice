"""Orange Pi PC Plus Auto-PA FastAPI Backend.

Provides:
- Non-blocking Lifespan management (SQLite WAL, Scheduler recovery, WebSocket broadcaster)
- Complete REST APIs for Dashboard, Schedules (with Pre-Synthesis & Window Guard), TTS Preview, Instant PA, Manual Relay & Emergency Stop
- Real-time WebSocket telemetry broadcasting at 1Hz
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, date
import gzip
import hashlib
import importlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import time
import uuid
import wave
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, UploadFile, File, Form
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator, field_validator, ConfigDict

from app.core import config
from app.api import security
from app.codeedit import pi as code_page
from app.db import database
from app.audio import audio_driver
from app.hardware import gpio_relay
from app.hardware import hardware_monitor
from app.hardware import rtc_time
from app.scheduler import scheduler_engine
from app.audio import tts_thai
from app.audio import preset_pregen
from app.services.node_hub import get_node_hub
from app.devices import catalog as device_catalog
from app.devices import routes as device_routes
from app.web import page as web_page

logger = logging.getLogger("OrangePiPA.Backend")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s")
scheduler_engine.configure_rotating_logging()

_active_websockets: set[WebSocket] = set()
_broadcast_task: asyncio.Task[Any] | None = None
_pa_test_lock = asyncio.Lock()
_test_pa_cooldown_seq: int = 0
_broadcast_submit_lock = asyncio.Lock()
_RESAMPLE_LOCKS: dict[str, asyncio.Lock] = {}
_STATIC_HTML_CACHE: dict[str, tuple[int, int, str, bytes, bytes]] = {}
login_rate_limiter = security.LoginRateLimiter(max_attempts=5, lockout_seconds=300)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _get_resample_lock(key: str) -> asyncio.Lock:
    if len(_RESAMPLE_LOCKS) > 256:
        for k in [k for k, lk in _RESAMPLE_LOCKS.items() if not lk.locked()]:
            _RESAMPLE_LOCKS.pop(k, None)
    lock = _RESAMPLE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _RESAMPLE_LOCKS[key] = lock
    return lock


def _sha256_file_streaming(path: Path, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hex digest in 64KB chunks to avoid OOM on 512MB RAM boards."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()
_PUBLIC_EXACT_PATHS = {
    "/",
    "/landing",
    "/login",
    "/favicon.ico",
    "/.well-known/appspecific/com.chrome.devtools.json",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/health",
    "/api/public/overview",
} | device_routes.PUBLIC_PATHS | code_page.PUBLIC_PATHS


def _get_lighting_gpio_config():
    """Load shared lighting gpio_config module lazily (optional on Master Lite)."""
    try:
        return importlib.import_module("ทดสอบระบบไฟ.gpio_config")
    except ModuleNotFoundError:
        return None


def _busy_text() -> str:
    """Why a new announcement must wait. Making the voice can take minutes, and then the first one looks lost."""
    preparing = scheduler_engine.get_scheduler_engine().preparing_status()
    if preparing:
        return (
            f"ประกาศก่อนหน้ากำลังสร้างเสียงอยู่ ({preparing['seconds']} วินาทีแล้ว) เสร็จแล้วจะประกาศเอง ไม่ต้องกดซ้ำ "
            "ถ้าไม่ต้องการแล้ว กดหยุดฉุกเฉิน"
        )
    return "ระบบกำลังเตรียมระบบเสียงหรือออกอากาศอยู่ กรุณารอให้จบรายการปัจจุบันก่อน"


def _ensure_pa_idle(
    engine: scheduler_engine.SchedulerEngine,
    *,
    ignore_pa_test_lock: bool = False,
    ignore_broadcast_submit_lock: bool = False,
) -> None:
    """Reject overlapping PA broadcast requests while the scheduler, test-pa, or child nodes are active."""
    q_busy = hasattr(engine, "broadcast_queue") and not engine.broadcast_queue.empty()
    cur_state = getattr(engine, "current_state", scheduler_engine.SystemState.STANDBY)
    node_busy = get_node_hub().has_active_broadcast()
    pa_busy = (not ignore_pa_test_lock) and _pa_test_lock.locked()
    submit_busy = (not ignore_broadcast_submit_lock) and _broadcast_submit_lock.locked()
    if cur_state != scheduler_engine.SystemState.STANDBY or q_busy or pa_busy or submit_busy or node_busy:
        raise HTTPException(
            status_code=409,
            detail=_busy_text(),
        )


def _get_offline_nodes(hub=None) -> list[dict[str, Any]]:
    """Return list of registered DB nodes that are currently offline."""
    active_hub = hub or get_node_hub()
    online_ids = set(active_hub.get_online_node_ids())
    offline: list[dict[str, Any]] = []
    for n in database.list_nodes():
        nid = str(n.get("node_id") or "")
        if nid and nid not in online_ids:
            offline.append(
                {
                    "node_id": nid,
                    "name": str(n.get("name") or nid),
                    "enabled": bool(int(n.get("enabled", 1))),
                }
            )
    return offline


def _enrich_node_version_fields(entry: dict[str, Any]) -> dict[str, Any]:
    """Attach fw_version, latest_fw_version, version_status, legacy_compat, and update_available to a node dict."""
    fw_ver = str(entry.get("fw_version") or "").strip()
    latest_fw = config.LATEST_CHILD_FW_VERSION
    ver_status = config.classify_version_status(fw_ver, latest_fw)
    entry["fw_version"] = fw_ver
    entry["latest_fw_version"] = latest_fw
    entry["version_status"] = ver_status
    entry["legacy_compat"] = ver_status in ("outdated", "unknown")
    entry["update_available"] = ver_status in ("outdated", "unknown")
    meta = get_node_hub().get_metadata(str(entry.get("node_id") or ""))
    entry["actions"] = [c for c in ("self_test", "reboot") if meta and device_catalog.supports(meta, c)]
    return entry


def _get_outdated_nodes(hub=None) -> list[dict[str, Any]]:
    """Return list of known/online child nodes whose fw_version is missing or older than LATEST_CHILD_FW_VERSION."""
    active_hub = hub or get_node_hub()
    latest_fw = config.LATEST_CHILD_FW_VERSION
    online_ids = set(active_hub.get_online_node_ids())
    seen: set[str] = set()
    outdated: list[dict[str, Any]] = []

    for row in database.list_nodes():
        nid = str(row.get("node_id") or "")
        if not nid:
            continue
        seen.add(nid)
        merged = active_hub.merge_live_node(dict(row))
        fw_ver = str(merged.get("fw_version") or "").strip()
        if config.is_version_outdated(fw_ver, latest_fw):
            outdated.append(
                {
                    "node_id": nid,
                    "name": str(merged.get("name") or nid),
                    "ip": str(merged.get("ip") or ""),
                    "fw_version": fw_ver,
                    "expected_version": latest_fw,
                }
            )

    for nid in sorted(online_ids - seen):
        merged = active_hub.merge_live_node({"node_id": nid, "name": nid, "ip": "", "fw_version": ""})
        fw_ver = str(merged.get("fw_version") or "").strip()
        if config.is_version_outdated(fw_ver, latest_fw):
            outdated.append(
                {
                    "node_id": nid,
                    "name": str(merged.get("name") or nid),
                    "ip": str(merged.get("ip") or ""),
                    "fw_version": fw_ver,
                    "expected_version": latest_fw,
                }
            )
    return outdated


def _get_safety_state() -> dict[str, Any]:
    try:
        restored_at = database.get_system_state("db_restored_at")
    except Exception:
        restored_at = None
    return {"clock_trusted": rtc_time.clock_is_trusted(), "db_restored_at": restored_at}


async def _run_safe_world_time_sync_once(engine: scheduler_engine.SchedulerEngine) -> bool:
    """Sync OS/RTC time from world clock ONLY when scheduler engine is STANDBY to avoid clock-jump disruption."""
    cur_state = getattr(engine, "current_state", scheduler_engine.SystemState.STANDBY)
    if cur_state != scheduler_engine.SystemState.STANDBY:
        logger.info(f"Deferring world time sync because scheduler state is {cur_state}")
        return False
    synced, t_str = await asyncio.to_thread(rtc_time.sync_time_from_http)
    if synced:
        logger.info(f"World time auto-sync successful: {t_str}")
    return bool(synced)

def _get_nodes_summary() -> dict[str, int]:
    return get_node_hub().get_nodes_summary()


async def _broadcast_telemetry_once(engine: scheduler_engine.SchedulerEngine) -> None:
    if not _active_websockets:
        return
    base_status = engine.get_realtime_status()
    status = dict(base_status)
    status["telemetry"] = dict(base_status)
    hw_status, rtc_info = await asyncio.gather(
        asyncio.to_thread(hardware_monitor.get_hardware_monitor().get_status),
        asyncio.to_thread(rtc_time.get_rtc_info),
    )
    status["hardware"] = hw_status
    status["network"] = {
        "eth0": config.OPI_LAN_IP,
        "wlan0": config.OPI_WIFI_IP,
    }
    status["rtc"] = rtc_info
    status["nodes_summary"] = _get_nodes_summary()

    payload_text = json.dumps(status, ensure_ascii=False, default=str)
    sockets = list(_active_websockets)

    async def _send_one(ws: WebSocket) -> WebSocket | None:
        try:
            if hasattr(ws, "send_text"):
                await asyncio.wait_for(ws.send_text(payload_text), timeout=2.0)
            else:
                await asyncio.wait_for(ws.send_json(status), timeout=2.0)
            return None
        except Exception:
            return ws

    results = await asyncio.gather(*(_send_one(ws) for ws in sockets), return_exceptions=True)
    dead_sockets = {
        ws for ws, res in zip(sockets, results)
        if isinstance(res, Exception) or res is not None
    }
    if dead_sockets:
        _active_websockets.difference_update(dead_sockets)


async def _telemetry_broadcast_loop(engine: scheduler_engine.SchedulerEngine) -> None:
    while True:
        try:
            await asyncio.sleep(1.0)
            if _active_websockets:
                await _broadcast_telemetry_once(engine)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in telemetry broadcast loop: {e}")


async def broadcast_preset_audio_status(payload: dict[str, Any]) -> None:
    """Broadcast preset audio generation status updates to all connected WebSocket clients."""
    if not _active_websockets:
        return
    dead_sockets = set()
    for ws in list(_active_websockets):
        try:
            await ws.send_json(payload)
        except Exception:
            dead_sockets.add(ws)
    _active_websockets.difference_update(dead_sockets)

def _is_benign_winerror_10054(context: dict[str, Any]) -> bool:
    exc = context.get("exception")
    if not isinstance(exc, ConnectionResetError):
        return False
    winerr = getattr(exc, "winerror", None)
    msg = str(context.get("message", ""))
    handle_repr = repr(context.get("handle", ""))
    transport_repr = repr(context.get("transport", ""))
    return (
        winerr == 10054
        or "_call_connection_lost" in msg
        or "_call_connection_lost" in handle_repr
        or "_ProactorBasePipeTransport" in transport_repr
    )


def _install_windows_proactor_exception_handler(loop: Any) -> None:
    previous_handler = loop.get_exception_handler()

    def _handler(active_loop: Any, context: dict[str, Any]) -> None:
        if _is_benign_winerror_10054(context):
            return
        if previous_handler is not None:
            previous_handler(active_loop, context)
        else:
            active_loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _install_windows_proactor_exception_handler(asyncio.get_running_loop())
    logger.info("Initializing Orange Pi Auto-PA system...")
    restored = database.restore_db_if_damaged()
    database.init_db()
    if restored is not None:
        logger.critical(f"The database was damaged; now using {restored or 'a new empty one'}")
        database.set_system_state("db_restored_at", datetime.now().isoformat())
        database.log_audit(
            actor="system_startup",
            action="กู้ฐานข้อมูลที่เสียหาย (DB_RESTORED)",
            target="pa_schedule.db",
            status="RECOVERED" if restored else "FAILED",
            details=f"ใช้สำเนา {restored}" if restored else "ไม่มีสำเนาที่ใช้ได้ จึงเริ่มด้วยตารางว่าง",
        )
    database.seed_thai_public_holidays(datetime.now().year)

    purged = database.cleanup_old_logs(days=30)
    if purged > 0:
        logger.info(f"Startup retention: purged {purged} audit logs older than 30 days")
        database.log_audit(
            actor="system_startup",
            action="ล้างประวัติเก่า (CLEANUP_AUDIT_LOGS)",
            target="audit_logs",
            status="SUCCESS",
            details=f"ล้างประวัติการทำงานเก่าเกิน 30 วันตอนเปิดระบบ ลบทั้งหมด {purged} รายการ",
        )

    app_settings = database.get_app_settings()
    try:
        lighting_cfg_mod = _get_lighting_gpio_config()
        if lighting_cfg_mod is not None and lighting_cfg_mod.CONFIG_PATH.exists():
            lighting_cfg = lighting_cfg_mod.load_config()
            db_ts = float(app_settings.get("relay_pin_updated_at", 0.0) or 0.0)
            cfg_ts = float(lighting_cfg.get("relay_pin_updated_at", 0.0) or 0.0)
            cfg_pin = str(lighting_cfg.get("output_pin", "")).strip().upper()
            if cfg_ts > db_ts and cfg_pin in config.GPIO_PROFILES:
                logger.info(
                    f"Boot reconciliation: config.json relay_pin ({cfg_pin}, ts={cfg_ts}) "
                    f"is newer than SQLite ({app_settings.get('relay_pin')}, ts={db_ts}); syncing SQLite."
                )
                app_settings = database.save_app_settings(
                    {"relay_pin": cfg_pin, "relay_pin_updated_at": cfg_ts}
                )
    except Exception as e:
        logger.warning(f"Boot reconciliation with lighting config skipped: {e}")

    gpio_relay.get_relay().set_pin_profile(app_settings.get("relay_pin", config.GPIO_PIN_NAME))
    audio_driver.get_audio_driver().set_master_volume(app_settings.get("master_volume", 100))
    engine = scheduler_engine.get_scheduler_engine()
    engine.prewarm_seconds = float(app_settings["prewarm_seconds"])
    engine.cooldown_seconds = float(app_settings["cooldown_seconds"])
    engine.set_broadcast_dispatcher(
        lambda wav_path, sched: _dispatch_wav_to_online_nodes(
            wav_path,
            engine,
            prewarm_override=(sched or {}).get("_dispatch_prewarm_sec"),
            target_node_ids=database.parse_target_nodes((sched or {}).get("target_nodes")) or None,
        )
    )
    engine.start()

    recovered = await engine.recover_on_boot() if await asyncio.to_thread(rtc_time.clock_is_trusted) else 0
    if recovered > 0:
        logger.warning(f"Boot recovery active: compensated {recovered} job(s)")

    global _broadcast_task
    _broadcast_task = asyncio.create_task(_telemetry_broadcast_loop(engine))

    async def _periodic_world_time_sync():
        await asyncio.sleep(2.0)
        while True:
            try:
                await _run_safe_world_time_sync_once(engine)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"World time auto-sync error: {e}")
            # A wrong clock holds every scheduled announcement, so ask often until it is right
            await asyncio.sleep(1800.0 if rtc_time.clock_is_trusted() else 30.0)

    _time_sync_task = asyncio.create_task(_periodic_world_time_sync())

    async def _keep_audio_ready() -> None:
        """Make missing sound now, and replace stand-in sound once the main voice service answers again."""
        while True:
            try:
                engine.prepare_missing_audio()
                await preset_pregen.reconcile_presets_on_startup(status_callback=broadcast_preset_audio_status)
            except Exception as e:
                logger.warning(f"Preparing announcement sound failed: {e}")
            await asyncio.sleep(1800.0)

    app.state.audio_ready_task = asyncio.create_task(_keep_audio_ready())
    # Sound files left by the removed college voice
    shutil.rmtree(config.AUDIO_CACHE_DIR.parent / "college_voice", ignore_errors=True)
    code_page.start_confirmation(app)

    yield

    logger.info("Shutting down Orange Pi Auto-PA system...")
    if _broadcast_task and not _broadcast_task.done():
        _broadcast_task.cancel()
    if not _time_sync_task.done():
        _time_sync_task.cancel()
    engine.shutdown()
    if not config.load_runtime_config().get("dispatch_only", False):
        relay = gpio_relay.get_relay()
        relay.force_off()

app = FastAPI(title="Orange Pi Auto-PA System", lifespan=lifespan)

app.add_middleware(GZipMiddleware, minimum_size=500)

@app.middleware("http")
async def add_security_and_cache_headers(request: Request, call_next):
    path = request.url.path
    is_public = (
        path in _PUBLIC_EXACT_PATHS
        or path.startswith("/static/")
        or path.startswith("/api/nodes/audio/")
        or path.startswith("/ws/")
    )
    if not is_public:
        cfg = config.load_runtime_config()
        if security.is_auth_required(request, cfg):
            session_token = request.cookies.get(security.SESSION_COOKIE_NAME)
            session = security.verify_session_cookie(session_token, security.get_session_secret(cfg))
            api_key_ok = security.verify_api_key(request.headers.get("x-api-key"), cfg["pa_api_key"])
            if not session and not api_key_ok:
                if path.startswith("/api/"):
                    return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
                return RedirectResponse(url="/login", status_code=302)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    if path.startswith("/api/tts/preview") or path.endswith("/audio") or path.startswith("/api/nodes/audio/"):
        response.headers["Content-Encoding"] = "identity"
        response.headers["Content-Disposition"] = "inline"
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    elif path.startswith("/static"):
        if any(path.lower().endswith(ext) for ext in [".webp", ".png", ".jpg", ".jpeg", ".svg", ".ico", ".wav"]):
            response.headers["Cache-Control"] = "public, max-age=604800"
    return response

STATIC_DIR = config.BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/api/init")
async def get_initial_system_state(start_date: str | None = None, end_date: str | None = None):
    """Consolidated initialization payload: pause status, presets, holidays, schedules, and calendar events."""
    now = datetime.now()
    bundle = database.get_init_bundle()
    calendar_events = generate_calendar_events(start_date=start_date, end_date=end_date, default_days=0)

    return {
        "pause": {"paused": bundle["master_pause"]},
        "paused": bundle["master_pause"],
        "presets": [preset_pregen.verify_preset_audio_state(p) for p in bundle["presets"]],
        "holidays": bundle["holidays"],
        "schedules": bundle["schedules"],
        "recent_logs": bundle.get("recent_logs", []),
        "settings": bundle.get("settings", {}),
        "active_schedule_profile": bundle.get("active_schedule_profile", database.DEFAULT_SCHEDULE_PROFILE),
        "schedule_profiles": bundle.get("schedule_profiles", list(database.DEFAULT_SCHEDULE_PROFILES)),
        "calendar_events": calendar_events,
        "server_time": now.isoformat(),
    }

_LAST_HEALTH_WRITE_MONOTONIC: float = 0.0
_HEALTH_WRITE_INTERVAL_SEC: float = 60.0

@app.get("/api/health")
async def get_system_health(response: Response) -> dict[str, Any]:
    """Report system health status: FastAPI, SQLite read/write, scheduler worker, and audio engine readiness."""
    global _LAST_HEALTH_WRITE_MONOTONIC
    health_status: dict[str, Any] = {
        "status": "ok",
        "timestamp": datetime.now().isoformat(),
        "services": {},
    }

    health_status["services"]["fastapi"] = {
        "status": "ok",
        "version": config.APP_VERSION,
    }

    db_ok = True
    db_details: dict[str, Any] = {}
    try:
        conn = database.get_db_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1 AS test_read")
            row = cur.fetchone()
            read_ok = bool(row and row["test_read"] == 1)

            cur.execute("PRAGMA journal_mode;")
            journal_mode = str(cur.fetchone()[0]).lower()

            cur.execute("PRAGMA synchronous;")
            sync_mode = cur.fetchone()[0]

            cur.execute("PRAGMA busy_timeout;")
            busy_timeout = cur.fetchone()[0]

            cur.execute("PRAGMA temp_store;")
            temp_store = cur.fetchone()[0]
            cur.execute("PRAGMA cache_size;")
            cache_size = cur.fetchone()[0]
        finally:
            conn.close()

        # Throttle SQLite write probe to <= 1 write / 60s to prevent SD card wear from public health polling
        mono_now = time.monotonic()
        if _LAST_HEALTH_WRITE_MONOTONIC == 0.0 or (mono_now - _LAST_HEALTH_WRITE_MONOTONIC) >= _HEALTH_WRITE_INTERVAL_SEC:
            now_ts = datetime.now().isoformat()
            database.set_system_state("health_check_ping", now_ts)
            stored_ts = database.get_system_state("health_check_ping")
            write_ok = bool(stored_ts == now_ts)
            if write_ok:
                _LAST_HEALTH_WRITE_MONOTONIC = mono_now
        else:
            write_ok = True

        db_ok = read_ok and write_ok
        db_details = {
            "read_ok": read_ok,
            "write_ok": write_ok,
            "journal_mode": journal_mode,
            "synchronous": sync_mode,
            "busy_timeout": busy_timeout,
            "temp_store": temp_store,
            "cache_size": cache_size,
        }
    except Exception as e:
        db_ok = False
        db_details = {"error": str(e)}

    health_status["services"]["database"] = {
        "status": "ok" if db_ok else "error",
        "details": db_details,
    }

    sched_ok = True
    sched_details: dict[str, Any] = {}
    try:
        engine = scheduler_engine.get_scheduler_engine()
        sched_details = {
            "running": getattr(engine.scheduler, "running", False),
            "state": str(getattr(engine, "current_state", "STANDBY")),
            "tick_running": getattr(engine, "_tick_running", False),
            "queue_size": engine.broadcast_queue.qsize() if hasattr(engine, "broadcast_queue") else 0,
        }
    except Exception as e:
        sched_ok = False
        sched_details = {"error": str(e)}

    health_status["services"]["scheduler"] = {
        "status": "ok" if sched_ok else "error",
        "details": sched_details,
    }

    audio_ok = True
    audio_details: dict[str, Any] = {}
    try:
        engine = scheduler_engine.get_scheduler_engine()
        driver = getattr(engine, "audio_driver", None) or scheduler_engine.get_audio_driver()
        is_playing = driver.is_playing() if hasattr(driver, "is_playing") else False
        audio_details = {
            "driver": driver.__class__.__name__,
            "is_playing": is_playing,
            "cache_dir": str(config.AUDIO_CACHE_DIR),
            "cache_dir_exists": config.AUDIO_CACHE_DIR.exists(),
        }
    except Exception as e:
        audio_ok = False
        audio_details = {"error": str(e)}

    health_status["services"]["audio"] = {
        "status": "ok" if audio_ok else "error",
        "details": audio_details,
    }

    overall_ok = db_ok and sched_ok and audio_ok
    health_status["status"] = "ok" if overall_ok else "degraded"
    try:
        eng_ref = scheduler_engine.get_scheduler_engine()
        health_status["boot_recovered_at"] = (
            getattr(eng_ref, "boot_recovered_at", None)
            or database.get_system_state("boot_recovered_at")
        )
    except Exception:
        health_status["boot_recovered_at"] = None
    try:
        health_status["offline_nodes"] = _get_offline_nodes()
    except Exception:
        health_status["offline_nodes"] = []
    try:
        health_status["active_schedule_profile"] = database.get_active_schedule_profile()
    except Exception:
        health_status["active_schedule_profile"] = database.DEFAULT_SCHEDULE_PROFILE
    health_status["memory"] = hardware_monitor.read_memory()
    health_status.update(_get_safety_state())
    health_status["app_version"] = config.APP_VERSION
    health_status["latest_child_fw_version"] = config.LATEST_CHILD_FW_VERSION
    try:
        health_status["outdated_nodes"] = _get_outdated_nodes()
    except Exception:
        health_status["outdated_nodes"] = []
    if not overall_ok:
        response.status_code = 503

    return health_status

class TTSPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str | None = None
    message: str | None = None
    voice: str = "female"
    speaker_gender: str | None = None
    speed: Any = "1.00x"
    use_chime: Any = True
    repeats: Any = 1
    use_outro: Any = True

    @model_validator(mode="before")
    @classmethod
    def resolve_preview_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            txt = data.get("text") or data.get("message")
            if not txt or not str(txt).strip():
                txt = "ทดสอบระบบเสียง วิทยาลัยเทคนิคแพร่"
            data["text"] = str(txt).strip()

            v = data.get("voice") or data.get("speaker_gender") or "female"
            data["voice"] = str(v).strip()

            sp = data.get("speed", "1.00x")
            if sp is None or str(sp).strip().lower() in ("auto", "default", "standard"):
                data["speed"] = "1.00x"
            elif isinstance(sp, (int, float)):
                if abs(sp - 1.0) < 0.05:
                    data["speed"] = "1.00x"
                elif abs(sp - 1.2) < 0.05:
                    data["speed"] = "1.20x"
                elif abs(sp - 0.92) < 0.05:
                    data["speed"] = "0.92x"
                elif abs(sp - 0.85) < 0.05:
                    data["speed"] = "0.85x"
                else:
                    data["speed"] = f"{sp:.2f}x"
            else:
                data["speed"] = str(sp).strip()

            uc = data.get("use_chime", True)
            if isinstance(uc, str):
                data["use_chime"] = uc.lower() in ("true", "1", "yes", "on")
            elif isinstance(uc, (int, float)):
                data["use_chime"] = bool(uc)

            rp = data.get("repeats", 1)
            try:
                data["repeats"] = max(1, min(3, int(rp)))
            except Exception:
                data["repeats"] = 1

            uo = data.get("use_outro", True)
            if isinstance(uo, str):
                data["use_outro"] = uo.lower() in ("true", "1", "yes", "on")
            elif isinstance(uo, (int, float)):
                data["use_outro"] = bool(uo)
        return data

class ScheduleCreateRequest(BaseModel):
    title: str = Field(..., min_length=1)
    message: str | None = None
    text: str | None = None
    scheduled_time: str = Field(..., min_length=1)
    voice: str = "female"
    speaker_gender: str | None = None
    speed: str = "1.20x"
    use_chime: bool = True
    repeats: int = 1
    use_outro: bool = True
    repeat_pattern: str = "daily"
    recurrence: str | None = None
    specific_date: str | None = None
    target_date: str | None = None
    preset_id: int | None = None
    auto_disable_weekly: int = 1
    auto_disable_days: int | None = None
    profile_name: str | None = None
    target_nodes: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def resolve_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("message") and data.get("text"):
                data["message"] = data["text"]
            elif not data.get("text") and data.get("message"):
                data["text"] = data["message"]
            if not data.get("voice") and data.get("speaker_gender"):
                data["voice"] = data["speaker_gender"]
            elif not data.get("speaker_gender") and data.get("voice"):
                data["speaker_gender"] = data["voice"]
            if not data.get("repeat_pattern") and data.get("recurrence"):
                data["repeat_pattern"] = data["recurrence"]
            elif not data.get("recurrence") and data.get("repeat_pattern"):
                data["recurrence"] = data["repeat_pattern"]
            if not data.get("specific_date") and data.get("target_date"):
                data["specific_date"] = data["target_date"]
            elif not data.get("target_date") and data.get("specific_date"):
                data["target_date"] = data["specific_date"]
            if "use_outro" in data and isinstance(data["use_outro"], str):
                data["use_outro"] = data["use_outro"].lower() in ("true", "1", "yes", "on")
        return data

    @model_validator(mode="after")
    def validate_message(self) -> "ScheduleCreateRequest":
        if not self.preset_id and not self.message and not self.text:
            raise ValueError("กรุณาระบุข้อความประกาศ (message)")
        if not self.message:
            self.message = self.text or ""
        return self

class ScheduleUpdateRequest(BaseModel):
    title: str | None = None
    message: str | None = None
    text: str | None = None
    scheduled_time: str | None = None
    voice: str | None = None
    speaker_gender: str | None = None
    speed: str | None = None
    use_chime: bool | None = None
    repeats: int | None = None
    use_outro: bool | None = None
    repeat_pattern: str | None = None
    recurrence: str | None = None
    specific_date: str | None = None
    target_date: str | None = None
    is_enabled: int | None = None
    preset_id: int | None = None
    auto_disable_weekly: int | None = None
    auto_disable_days: int | None = None
    profile_name: str | None = None
    target_nodes: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def resolve_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("message") and data.get("text"):
                data["message"] = data["text"]
            if not data.get("voice") and data.get("speaker_gender"):
                data["voice"] = data["speaker_gender"]
            if not data.get("repeat_pattern") and data.get("recurrence"):
                data["repeat_pattern"] = data["recurrence"]
            if not data.get("specific_date") and data.get("target_date"):
                data["specific_date"] = data["target_date"]
            if "use_outro" in data and isinstance(data["use_outro"], str):
                data["use_outro"] = data["use_outro"].lower() in ("true", "1", "yes", "on")
        return data

class ScheduleProfileActivateRequest(BaseModel):
    profile_name: str = Field(..., min_length=1, max_length=100)


class InstantBroadcastRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = ""
    voice: str = "female"
    speed: str = "1.20x"
    use_chime: bool = True
    repeats: int = 1
    use_outro: bool = True
    mode: str = "standard"  # "standard" (60s) or "urgent" (5s)
    prewarm_seconds: float | None = Field(None, ge=0.0, le=120.0)
    preset_id: int | None = None
    retention: str = "none"
    title: str | None = None
    target_nodes: list[str] | None = None


class NodeToggleRequest(BaseModel):
    enabled: bool


class NodeRelayRequest(BaseModel):
    state: int = Field(..., ge=0, le=1)


class NodeVolumeRequest(BaseModel):
    volume: int = Field(..., ge=0, le=100)


class NodeRenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)

class TestBroadcastPARequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = ""
    voice: str = "female"
    speed: str = "1.00x"
    use_chime: bool = True
    repeats: int = 1
    use_outro: bool = False
    preset_id: int | None = None

class RelayManualRequest(BaseModel):
    state: bool
    auto_off_seconds: int = Field(0, ge=0, le=86400)

class HardwareTestRelayRequest(BaseModel):
    duration: float = Field(3.0, ge=0.1, le=10.0)

class HardwareTestSpeakerRequest(BaseModel):
    duration: float = Field(1.5, ge=0.1, le=10.0)
    frequency: float = Field(880.0, ge=100.0, le=5000.0)

class TimeSyncRequest(BaseModel):
    client_timestamp: str = ""
    source: str | None = None

class FactoryResetRequest(BaseModel):
    confirm: bool

class PresetCreateRequest(BaseModel):
    title: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)
    voice: str = "female"
    speed: float | str = 1.0
    use_chime: bool | int | str = True
    repeats: int | str = 1
    use_outro: bool | int | str = True

    @field_validator("speed", mode="before")
    @classmethod
    def parse_speed(cls, v: Any) -> float:
        if v is None:
            return 1.0
        if isinstance(v, str):
            v_clean = v.lower().replace("x", "").strip()
            try:
                return float(v_clean)
            except ValueError:
                return 1.0
        return float(v)

    @field_validator("use_chime", mode="before")
    @classmethod
    def parse_use_chime(cls, v: Any) -> bool:
        if v is None:
            return True
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes")
        return bool(v)

    @field_validator("repeats", mode="before")
    @classmethod
    def parse_repeats(cls, v: Any) -> int:
        if v is None:
            return 1
        try:
            return int(v)
        except (ValueError, TypeError):
            return 1

    @field_validator("use_outro", mode="before")
    @classmethod
    def parse_use_outro(cls, v: Any) -> bool:
        if v is None:
            return True
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes")
        return bool(v)

class PresetUpdateRequest(BaseModel):
    title: str | None = None
    text: str | None = None
    voice: str | None = None
    speed: float | str | None = None
    use_chime: bool | int | str | None = None
    repeats: int | str | None = None
    use_outro: bool | int | str | None = None

    @field_validator("speed", mode="before")
    @classmethod
    def parse_speed_opt(cls, v: Any) -> float | None:
        if v is None:
            return None
        if isinstance(v, str):
            v_clean = v.lower().replace("x", "").strip()
            try:
                return float(v_clean)
            except ValueError:
                return 1.0
        return float(v)

    @field_validator("use_chime", mode="before")
    @classmethod
    def parse_use_chime_opt(cls, v: Any) -> bool | None:
        if v is None:
            return None
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes")
        return bool(v)

    @field_validator("repeats", mode="before")
    @classmethod
    def parse_repeats_opt(cls, v: Any) -> int | None:
        if v is None:
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            return 1

    @field_validator("use_outro", mode="before")
    @classmethod
    def parse_use_outro_opt(cls, v: Any) -> bool | None:
        if v is None:
            return None
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes")
        return bool(v)

class HolidayCreateRequest(BaseModel):
    name: str | None = None
    title: str | None = None
    start_date: str = Field(..., min_length=10)
    end_date: str = Field(..., min_length=10)
    holiday_type: str = "custom"  # "public", "custom", "term_break"
    enabled: bool | int | None = 1
    is_active: bool | int | None = None
    is_recurring: bool | int | None = 0

    @model_validator(mode="before")
    @classmethod
    def resolve_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name") and data.get("title"):
                data["name"] = data["title"]
            elif not data.get("title") and data.get("name"):
                data["title"] = data["name"]
            if data.get("enabled") is None and data.get("is_active") is not None:
                data["enabled"] = data["is_active"]
            elif data.get("is_active") is None and data.get("enabled") is not None:
                data["is_active"] = data["enabled"]
        return data

    @model_validator(mode="after")
    def validate_name(self) -> "HolidayCreateRequest":
        if not self.name and not self.title:
            raise ValueError("กรุณาระบุชื่อวันหยุด (name/title)")
        if not self.name:
            self.name = self.title
        return self

class HolidayUpdateRequest(BaseModel):
    name: str | None = None
    title: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    holiday_type: str | None = None
    enabled: bool | int | None = None
    is_active: bool | int | None = None
    is_recurring: bool | int | None = None

    @model_validator(mode="before")
    @classmethod
    def resolve_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("name") and data.get("title"):
                data["name"] = data["title"]
            if data.get("enabled") is None and data.get("is_active") is not None:
                data["enabled"] = data["is_active"]
        return data

class SystemPauseRequest(BaseModel):
    paused: bool


class SystemSettingsRequest(BaseModel):
    prewarm_seconds: int = 60
    cooldown_seconds: int = 10
    default_voice: str = "female"
    default_speed: str = "1.00x"
    default_use_chime: bool = True
    default_use_outro: bool = True
    master_volume: int = 80
    relay_pin: str = "PA20"


class LightingRelayRequest(BaseModel):
    active: bool
    source: str = "lighting"

class BulkDeleteLogsRequest(BaseModel):
    ids: list[int]


class BoardVolumeRequest(BaseModel):
    volume_percent: int = Field(ge=0, le=100)
    muted: bool | None = None


@app.get("/api/audio/board-volume")
async def get_board_alsa_volume():
    """Read live ALSA hardware audio mixer volume and mute status from the board."""
    drv = audio_driver.get_audio_driver()
    return drv.get_board_alsa_status()


@app.post("/api/audio/board-volume")
async def set_board_alsa_volume(req: BoardVolumeRequest):
    """Apply live ALSA hardware audio volume & mute to the board and persist master_volume."""
    drv = audio_driver.get_audio_driver()
    res = drv.set_board_alsa_volume(req.volume_percent, muted=req.muted)
    try:
        current = database.get_app_settings()
        current["master_volume"] = int(req.volume_percent)
        database.save_app_settings(current)
    except Exception:
        pass
    database.log_audit(
        actor="web_operator",
        action="ปรับระดับเสียงบอร์ด ALSA (BOARD_ALSA_VOLUME)",
        target="ALSA_MIXER",
        status="SUCCESS",
        details=f"ตั้งค่าเสียงบอร์ด {res.get('volume_percent')}% ({'ปิดเสียง' if res.get('muted') else 'เปิดเสียง'}) ผ่าน {res.get('control')}",
    )
    return res

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


def _serve_static_html(filename: str, fallback_html: str):
    headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
        "Vary": "Cookie",
    }
    target_file = STATIC_DIR / filename
    if target_file.exists():
        return FileResponse(target_file, headers=headers)
    return HTMLResponse(fallback_html, headers=headers)


def _serve_cached_index_html(request: Request, filename: str, fallback_html: str) -> Response:
    """Serve index.html with ETag (mtime-size) + 304 Not Modified + pre-gzipped RAM cache."""
    target_file = STATIC_DIR / filename
    if not target_file.exists():
        return HTMLResponse(
            fallback_html,
            headers={"Cache-Control": "no-cache", "Vary": "Accept-Encoding, Cookie"},
        )
    mtime_ns, size = web_page.page_signature(target_file)
    cache_key = str(target_file)
    cached = _STATIC_HTML_CACHE.get(cache_key)
    if cached is None or cached[0] != mtime_ns or cached[1] != size:
        raw_bytes = web_page.build_page(target_file)
        gz_bytes = gzip.compress(raw_bytes, compresslevel=9)
        etag = f'"{mtime_ns}-{size}"'
        cached = (mtime_ns, size, etag, raw_bytes, gz_bytes)
        _STATIC_HTML_CACHE[cache_key] = cached

    _, _, etag, raw_bytes, gz_bytes = cached
    base_headers = {
        "ETag": etag,
        "Cache-Control": "no-cache",
        "Vary": "Accept-Encoding, Cookie",
    }
    inm = (request.headers.get("if-none-match") or "").strip()
    if inm:
        if inm == "*":
            return Response(status_code=304, headers=base_headers)
        norm_etag = etag[2:] if etag.startswith("W/") else etag
        inm_tags = [
            (t[2:] if t.startswith("W/") else t)
            for t in (part.strip() for part in inm.split(","))
            if t
        ]
        if norm_etag in inm_tags:
            return Response(status_code=304, headers=base_headers)

    accept_enc = (request.headers.get("accept-encoding") or "").lower()
    if "gzip" in accept_enc:
        gz_headers = dict(base_headers)
        gz_headers["Content-Encoding"] = "gzip"
        return Response(content=gz_bytes, media_type="text/html; charset=utf-8", headers=gz_headers)
    return Response(content=raw_bytes, media_type="text/html; charset=utf-8", headers=base_headers)


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    cfg = config.load_runtime_config()
    if security.is_auth_required(request, cfg):
        token = request.cookies.get(security.SESSION_COOKIE_NAME)
        session = security.verify_session_cookie(token, security.get_session_secret(cfg))
        if not session:
            return _serve_static_html(
                "landing.html",
                "<h1>PTC SmartVoice Auto-PA</h1><p><a href='/login'>Login</a></p>",
            )
    return _serve_cached_index_html(
        request,
        "index.html",
        "<h1>Orange Pi Auto-PA System</h1><p>Dashboard file static/index.html not found.</p>",
    )


@app.get("/landing", response_class=HTMLResponse)
async def serve_landing():
    return _serve_static_html(
        "landing.html",
        "<h1>PTC SmartVoice Auto-PA</h1><p><a href='/login'>Login</a></p>",
    )


@app.get("/login", response_class=HTMLResponse)
async def serve_login():
    return _serve_static_html(
        "login.html",
        "<h1>Login - PTC SmartVoice Auto-PA</h1>",
    )


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, request: Request, response: Response):
    cfg = config.load_runtime_config()
    client_ip = security.get_client_ip(request)
    locked, retry_after = login_rate_limiter.is_locked(client_ip)
    if locked:
        raise HTTPException(
            status_code=429,
            detail=f"พยายามเข้าสู่ระบบผิดพลาดหลายครั้ง กรุณารอ {retry_after} วินาที",
            headers={"Retry-After": str(retry_after)},
        )

    if not security.verify_admin_credentials(req.username, req.password, cfg):
        now_locked, lock_sec = login_rate_limiter.record_failure(client_ip)
        database.log_audit(
            actor=req.username,
            action="LOGIN_FAILED",
            target=client_ip,
            status="LOCKED" if now_locked else "DENIED",
            details=f"ip={client_ip}",
        )
        if now_locked:
            raise HTTPException(
                status_code=429,
                detail=f"พยายามเข้าสู่ระบบผิดพลาดหลายครั้ง กรุณารอ {lock_sec} วินาที",
                headers={"Retry-After": str(lock_sec)},
            )
        raise HTTPException(status_code=401, detail="ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")

    login_rate_limiter.reset(client_ip)
    token = security.create_session_cookie(req.username, security.get_session_secret(cfg))
    response.set_cookie(
        key=security.SESSION_COOKIE_NAME,
        value=token,
        max_age=security.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
    )
    database.log_audit(
        actor=req.username,
        action="LOGIN_SUCCESS",
        target=client_ip,
        status="SUCCESS",
        details=f"ip={client_ip}",
    )
    return {"authenticated": True, "username": req.username}


@app.post("/api/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(key=security.SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False}


@app.get("/api/auth/me")
async def auth_me(request: Request):
    cfg = config.load_runtime_config()
    token = request.cookies.get(security.SESSION_COOKIE_NAME)
    session = security.verify_session_cookie(token, security.get_session_secret(cfg))
    if not session:
        return {"authenticated": False, "username": None}
    return {"authenticated": True, "username": session["u"]}


@app.get("/api/public/overview")
async def get_public_overview():
    engine = scheduler_engine.get_scheduler_engine()
    relay = gpio_relay.get_relay()
    hub = get_node_hub()
    online_ids = set(hub.get_online_node_ids())
    db_nodes = database.list_nodes()
    public_nodes = []
    seen_public: set[str] = set()
    for row in db_nodes:
        merged = hub.merge_live_node(dict(row))
        if str(merged.get("ip") or "").strip().lower() == "testclient":
            continue
        nid = merged["node_id"]
        seen_public.add(nid)
        is_online = nid in online_ids
        _enrich_node_version_fields(merged)
        public_nodes.append(
            {
                "node_id": nid,
                "name": merged.get("name") or nid,
                "online": is_online,
                "state": str(merged.get("state") or ("ONLINE" if is_online else "OFFLINE")).upper(),
                "relay_state": int(merged.get("relay_state") or 0),
                "volume": int(merged.get("volume")) if merged.get("volume") is not None else 80,
                "cpu_temp": merged.get("cpu_temp"),
                "enabled": bool(merged.get("enabled", 1)),
                "fw_version": merged.get("fw_version", ""),
                "version_status": merged.get("version_status", "unknown"),
                "update_available": bool(merged.get("update_available", False)),
                "id_conflict": bool(merged.get("id_conflict", False)),
                "ip_conflict": bool(merged.get("ip_conflict", False)),
            }
        )
    for nid in sorted(online_ids - seen_public):
        merged = hub.merge_live_node({"node_id": nid, "name": nid, "ip": "", "fw_version": ""})
        if str(merged.get("ip") or "").strip().lower() == "testclient":
            continue
        _enrich_node_version_fields(merged)
        public_nodes.append(
            {
                "node_id": nid,
                "name": merged.get("name") or nid,
                "online": True,
                "state": str(merged.get("state") or "ONLINE").upper(),
                "relay_state": int(merged.get("relay_state") or 0),
                "volume": int(merged.get("volume")) if merged.get("volume") is not None else 80,
                "cpu_temp": merged.get("cpu_temp"),
                "enabled": True,
                "fw_version": merged.get("fw_version", ""),
                "version_status": merged.get("version_status", "unknown"),
                "update_available": bool(merged.get("update_available", False)),
                "id_conflict": bool(merged.get("id_conflict", False)),
                "ip_conflict": bool(merged.get("ip_conflict", False)),
            }
        )
    today_schedules = database.get_today_schedules(enabled_only=True)
    relay_active = bool(await asyncio.to_thread(relay.is_on))
    raw_state = getattr(engine, "current_state", "STANDBY")
    state_str = raw_state.value if hasattr(raw_state, "value") else str(raw_state)
    return {
        "school_name": "วิทยาลัยเทคนิคแพร่",
        "system_name": "PTC SmartVoice Auto-PA",
        "server_time": datetime.now().isoformat(),
        "system_state": state_str,
        "relay_active": relay_active,
        "upcoming_count": len(today_schedules),
        "online_nodes": sum(1 for n in public_nodes if n["online"]),
        "total_nodes": len(public_nodes),
        "nodes": public_nodes,
    }


@app.get("/api/remote/summary")
async def get_remote_summary():
    engine = scheduler_engine.get_scheduler_engine()
    relay = gpio_relay.get_relay()
    hub = get_node_hub()
    db_nodes = database.list_nodes()
    online_ids = set(hub.get_online_node_ids())
    total_ids = {n["node_id"] for n in db_nodes} | online_ids
    today_schedules = database.get_today_schedules(enabled_only=True)
    relay_active = bool(await asyncio.to_thread(relay.is_on))
    raw_state = getattr(engine, "current_state", "STANDBY")
    state_str = raw_state.value if hasattr(raw_state, "value") else str(raw_state)
    return {
        "state": state_str,
        "relay_active": relay_active,
        "master_pause": bool(database.get_master_pause()),
        "online_nodes": len(online_ids),
        "total_nodes": len(total_ids),
        "offline_nodes": _get_offline_nodes(hub),
        "boot_recovered_at": (
            getattr(engine, "boot_recovered_at", None)
            or database.get_system_state("boot_recovered_at")
        ),
        "active_schedule_profile": database.get_active_schedule_profile(),
        **_get_safety_state(),
        "app_version": config.APP_VERSION,
        "latest_child_fw_version": config.LATEST_CHILD_FW_VERSION,
        "outdated_nodes": _get_outdated_nodes(hub),
        "upcoming_count": len(today_schedules),
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/nodes")
async def get_nodes_status():
    hub = get_node_hub()
    online_ids = set(hub.get_online_node_ids())
    db_nodes = database.list_nodes()
    seen = set()
    items = []
    for row in db_nodes:
        nid = row["node_id"]
        seen.add(nid)
        entry = hub.merge_live_node(dict(row))
        entry["online"] = nid in online_ids
        _enrich_node_version_fields(entry)
        items.append(entry)
    for nid in sorted(online_ids - seen):
        entry = hub.merge_live_node(
            {
                "node_id": nid,
                "name": nid,
                "gpio_pin": config.GPIO_PIN_NAME,
                "ip": "",
                "enabled": 1,
                "relay_state": 0,
                "state": "ONLINE",
                "cpu_temp": None,
                "disk_free_mb": None,
                "app_version": "",
                "fw_version": "",
                "last_seen": None,
                "online": True,
            }
        )
        entry["online"] = True
        _enrich_node_version_fields(entry)
        items.append(entry)
    distinct_versions = {str(x.get("fw_version") or "").strip() for x in items}
    outdated_count = sum(1 for x in items if x.get("update_available"))
    conflict_count = sum(1 for x in items if x.get("id_conflict") or x.get("ip_conflict"))
    return {
        "nodes": items,
        "online_count": len(online_ids),
        "total_count": len(items),
        "outdated_count": outdated_count,
        "conflict_count": conflict_count,
        "mixed_versions": len(distinct_versions) > 1,
    }


@app.get("/api/nodes/audio/{sha256}")
async def get_node_cached_audio(sha256: str, request: Request, sr: int | None = None):
    cfg = config.load_runtime_config()
    if not security.verify_node_token(request.headers.get("x-node-token"), cfg["node_token"]):
        raise HTTPException(status_code=401, detail="Invalid node token")
    if not _SHA256_RE.fullmatch(sha256):
        raise HTTPException(status_code=400, detail="Invalid sha256 digest")
    cache_root = config.AUDIO_CACHE_DIR.resolve()
    target = (cache_root / f"{sha256}.wav").resolve()
    if target.parent != cache_root or not target.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found")

    allowed_rates = (16000, 22050, 44100)
    if sr is not None:
        target_sr = sr if sr in allowed_rates else 0
    else:
        cfg_sr = int(cfg.get("node_audio_sample_rate", 0) or 0)
        target_sr = cfg_sr if cfg_sr in allowed_rates else 0

    if target_sr > 0:
        resampled = (cache_root / f"{sha256}_{target_sr}.wav").resolve()
        if resampled.parent == cache_root:
            if resampled.is_file() and resampled.stat().st_size > 44:
                return FileResponse(path=str(resampled), media_type="audio/wav")
            ffmpeg_bin = shutil.which("ffmpeg")
            if ffmpeg_bin:
                async with _get_resample_lock(f"{sha256}_{target_sr}"):
                    if resampled.is_file() and resampled.stat().st_size > 44:
                        return FileResponse(path=str(resampled), media_type="audio/wav")
                    tmp_out = (cache_root / f".{sha256}_{target_sr}_{uuid.uuid4().hex[:6]}.tmp.wav").resolve()
                    try:
                        proc = await asyncio.to_thread(
                            subprocess.run,
                            [
                                ffmpeg_bin,
                                "-y",
                                "-loglevel",
                                "error",
                                "-i",
                                str(target),
                                "-ac",
                                "1",
                                "-ar",
                                str(target_sr),
                                "-c:a",
                                "pcm_s16le",
                                str(tmp_out),
                            ],
                            capture_output=True,
                            check=False,
                            timeout=30,
                        )
                        if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 44:
                            tmp_out.replace(resampled)
                            return FileResponse(path=str(resampled), media_type="audio/wav")
                    except Exception as exc:
                        logger.warning(f"Lazy WAV resample ({target_sr}Hz) failed for {sha256}: {exc}")
                    finally:
                        tmp_out.unlink(missing_ok=True)

    return FileResponse(path=str(target), media_type="audio/wav")


@app.post("/api/nodes/{node_id}/toggle")
async def toggle_child_node(node_id: str, req: NodeToggleRequest):
    updated = database.set_node_enabled(node_id, req.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="Node not found")
    hub = get_node_hub()
    hub.invalidate_nodes_cache()
    online_ids = set(hub.get_online_node_ids())
    node_row = next((n for n in database.list_nodes() if n["node_id"] == node_id), None)
    if not node_row:
        raise HTTPException(status_code=404, detail="Node not found")
    result = dict(node_row)
    result["online"] = node_id in online_ids
    database.log_audit(
        actor="web_operator",
        action="TOGGLE_CHILD_NODE",
        target=node_id,
        status="SUCCESS",
        details=f"enabled={req.enabled}",
    )
    return result


@app.post("/api/nodes/{node_id}/relay")
async def control_child_node_relay(node_id: str, req: NodeRelayRequest):
    state_int = int(req.state)
    dispatched = await get_node_hub().dispatch_command(
        {"cmd": "relay_manual", "state": state_int},
        target_node_ids=[node_id],
    )
    ok = bool(dispatched.get(node_id, False))
    database.log_audit(
        actor="web_operator",
        action="CHILD_NODE_RELAY_MANUAL",
        target=node_id,
        status="SUCCESS" if ok else "OFFLINE",
        details=f"state={state_int}",
    )
    return {
        "success": ok,
        "node_id": node_id,
        "state": state_int,
        "dispatched": dispatched,
    }


@app.post("/api/nodes/{node_id}/volume")
async def control_child_node_volume(node_id: str, req: NodeVolumeRequest):
    vol = int(req.volume)
    database.set_node_volume(node_id, vol)
    dispatched = await get_node_hub().dispatch_command(
        {"cmd": "set_volume", "volume": vol},
        target_node_ids=[node_id],
    )
    ok = bool(dispatched.get(node_id, False))
    database.log_audit(
        actor="web_operator",
        action="CHILD_NODE_VOLUME",
        target=node_id,
        status="SUCCESS" if ok else "OFFLINE",
        details=f"volume={vol}%",
    )
    return {
        "success": ok,
        "node_id": node_id,
        "volume": vol,
        "dispatched": dispatched,
    }


@app.post("/api/nodes/{node_id}/rename")
async def rename_child_node(node_id: str, req: NodeRenameRequest):
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="ชื่อบอร์ดต้องไม่ว่าง")
    existing_nodes = database.list_nodes()
    dup = next(
        (
            n for n in existing_nodes
            if n["node_id"] != node_id and str(n.get("name") or "").strip().lower() == clean_name.lower()
        ),
        None,
    )
    if dup:
        raise HTTPException(
            status_code=409,
            detail=f"ชื่อโซน '{clean_name}' ซ้ำกับบอร์ด {dup['node_id']} กรุณาใช้ชื่ออื่น",
        )
    updated = database.set_node_name(node_id, clean_name)
    if not updated:
        raise HTTPException(status_code=404, detail="Node not found")
    hub = get_node_hub()
    hub.invalidate_nodes_cache()
    online_ids = set(hub.get_online_node_ids())
    nvs_synced = False
    if node_id in online_ids and device_catalog.supports(hub.get_metadata(node_id), "update_config"):
        res = await hub.dispatch_command(
            {"cmd": "update_config", "node_name": clean_name, "no_reboot": True},
            target_node_ids=[node_id],
        )
        nvs_synced = bool(res.get(node_id))
    node_row = next((n for n in database.list_nodes() if n["node_id"] == node_id), None)
    if not node_row:
        raise HTTPException(status_code=404, detail="Node not found")
    result = hub.merge_live_node(dict(node_row))
    result["online"] = node_id in online_ids
    result["nvs_synced"] = nvs_synced
    database.log_audit(
        actor="web_operator",
        action="RENAME_CHILD_NODE",
        target=node_id,
        status="SUCCESS",
        details=f"name={clean_name}, nvs_synced={nvs_synced}",
    )
    return result


@app.delete("/api/nodes/{node_id}")
async def delete_child_node(node_id: str):
    hub = get_node_hub()
    ws = hub._connections.get(node_id)
    if ws is not None:
        hub.disconnect(node_id, ws)
        try:
            await asyncio.wait_for(ws.close(code=1000), timeout=1.0)
        except Exception:
            pass
    deleted = database.delete_node(node_id)
    hub.clear_node_state(node_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Node not found")
    database.log_audit(
        actor="web_operator",
        action="DELETE_CHILD_NODE",
        target=node_id,
        status="SUCCESS",
        details=f"node_id={node_id}",
    )
    return {"deleted": True, "node_id": node_id}

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Return 204 No Content for browser favicon queries."""
    return Response(status_code=204)

@app.get("/.well-known/appspecific/com.chrome.devtools.json", include_in_schema=False)
async def chrome_devtools_well_known():
    """Return 204 No Content for Chrome DevTools automatic workspace probe."""
    return Response(status_code=204)

@app.get("/api/status")
async def get_system_status():
    """Retrieve full system status snapshot."""
    engine = scheduler_engine.get_scheduler_engine()
    relay = gpio_relay.get_relay()
    telemetry = engine.get_realtime_status()
    rtc_data, hw_data = await asyncio.gather(
        asyncio.to_thread(rtc_time.get_rtc_info),
        asyncio.to_thread(hardware_monitor.get_hardware_monitor().get_status),
    )
    relay_on = relay.is_on_fast() if hasattr(relay, "is_on_fast") else await asyncio.to_thread(relay.is_on)
    phys_pin = getattr(relay, "physical_pin", config.GPIO_PHYSICAL_PIN)
    if not isinstance(phys_pin, int):
        phys_pin = config.GPIO_PHYSICAL_PIN

    return {
        "state": engine.current_state.value,
        "relay_state": "ON" if relay_on else "OFF",
        "relay_physical_pin": phys_pin,
        "server_time": datetime.now().isoformat(),
        "network": {
            "eth0": config.OPI_LAN_IP,
            "wlan0": config.OPI_WIFI_IP,
        },
        "rtc": rtc_data,
        "telemetry": telemetry,
        "hardware": hw_data,
    }

@app.post("/api/tts/preview")
async def generate_tts_preview(req: TTSPreviewRequest):
    """Generate on-demand audio and return WAV file for in-browser listening."""
    try:
        res = await asyncio.to_thread(
            tts_thai.synthesize_announcement,
            text=req.text,
            voice=req.voice,
            speed=req.speed,
            use_chime=req.use_chime,
            repeats=req.repeats,
            use_outro=req.use_outro,
        )
        audio_file = Path(res["audio_path"])
        if not audio_file.exists():
            raise HTTPException(status_code=500, detail="Audio generation failed.")
        return FileResponse(
            path=audio_file,
            media_type="audio/wav",
            content_disposition_type="inline",
            headers={
                "Content-Disposition": "inline",
                "Content-Encoding": "identity",
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store, no-cache, must-revalidate",
            },
        )
    except Exception as e:
        logger.error(f"TTS Preview error: {e}")
        status = 503 if "ไม่สามารถสังเคราะห์เสียงพูดได้" in str(e) else 500
        raise HTTPException(status_code=status, detail=f"เกิดข้อผิดพลาดในการสังเคราะห์เสียง: {e}")


CHAIN_TRANSITION_GAP_SEC: float = 2.0

def compute_schedule_chaining(
    target_dt: datetime,
    audio_duration: float,
    repeat_pattern: str = "daily",
    specific_date: str | None = None,
    exclude_id: int | None = None,
    profile_name: str | None = None,
    db_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Compute sequential queue order and chaining info for schedules sharing the same minute/window in the same profile."""
    schedules = database.list_schedules(db_path=db_path, enabled_only=True)
    eff_profile = (str(profile_name or "").strip()) or database.DEFAULT_SCHEDULE_PROFILE

    matching_candidates = []
    target_hour = target_dt.hour
    target_minute = target_dt.minute

    for s in schedules:
        if exclude_id is not None and s["id"] == exclude_id:
            continue
        s_profile = (str(s.get("profile_name") or "").strip()) or database.DEFAULT_SCHEDULE_PROFILE
        if s_profile != eff_profile:
            continue

        s_dt = database.safe_parse_schedule_dt(s.get("scheduled_time"))
        if s_dt is None:
            continue
        s_pat = s.get("repeat_pattern", "daily")
        s_spec = s.get("specific_date")

        pat_overlap = True
        if repeat_pattern == "weekdays" and s_pat == "weekends":
            pat_overlap = False
        elif repeat_pattern == "weekends" and s_pat == "weekdays":
            pat_overlap = False
        elif repeat_pattern == "once" and s_pat == "once":
            if specific_date and s_spec and specific_date != s_spec:
                pat_overlap = False

        if not pat_overlap:
            continue

        s_dur = float(s.get("audio_duration") or 0.0)
        s_hour = s_dt.hour
        s_minute = s_dt.minute

        exact_minute_match = (s_hour == target_hour and s_minute == target_minute)

        s_aligned = target_dt.replace(hour=s_hour, minute=s_minute, second=s_dt.second, microsecond=0)
        s_end = s_aligned + timedelta(seconds=s_dur + CHAIN_TRANSITION_GAP_SEC)
        target_aligned = target_dt.replace(second=0, microsecond=0)

        window_overlap = (s_aligned <= target_aligned < s_end)

        if exact_minute_match or window_overlap:
            matching_candidates.append(s)

    if not matching_candidates:
        queue_order = 1
        chaining_info = {
            "is_chained": False,
            "queue_order": 1,
            "chained_after_title": None,
            "estimated_actual_start_time": target_dt.strftime("%H:%M:%S"),
            "total_chain_duration_sec": round(audio_duration, 1),
        }
        return queue_order, chaining_info

    matching_candidates.sort(
        key=lambda x: (
            database.normalize_local_naive(x["scheduled_time"]).strftime("%H:%M"),
            int(x.get("queue_order") or 1),
            x["id"],
        )
    )

    max_order = max(int(s.get("queue_order") or 1) for s in matching_candidates)
    queue_order = max_order + 1

    earliest_s = matching_candidates[0]
    base_start_dt = database.normalize_local_naive(earliest_s["scheduled_time"]).replace(
        year=target_dt.year, month=target_dt.month, day=target_dt.day
    )

    preceding_duration = sum(float(s.get("audio_duration") or 0.0) for s in matching_candidates)
    preceding_gaps = len(matching_candidates) * CHAIN_TRANSITION_GAP_SEC
    est_start_dt = base_start_dt + timedelta(seconds=preceding_duration + preceding_gaps)

    total_chain_dur = preceding_duration + preceding_gaps + audio_duration
    prev_title = matching_candidates[-1]["title"]

    chaining_info = {
        "is_chained": True,
        "queue_order": queue_order,
        "chained_after_title": prev_title,
        "estimated_actual_start_time": est_start_dt.strftime("%H:%M:%S"),
        "total_chain_duration_sec": round(total_chain_dur, 1),
    }
    return queue_order, chaining_info

def sync_chain_chimes_and_audio(db_path: Path | str | None = None, unchain_restore: bool = False) -> list[int]:
    """Inspect all enabled schedules, group them into sequential clusters by time/overlap,
    and automatically configure use_chime and use_outro:
      - Standalone (len == 1):
          keeps original use_chime and use_outro (or restores to True if unchain_restore=True)
      - Chained Cluster (len >= 2):
          * Queue 1 (first): use_chime=True, use_outro=False, chime_rounds=1
          * Queue 2..N-1 (middle): use_chime=False, use_outro=False, chime_rounds=0
          * Queue N (last): use_chime=False, use_outro=True, chime_rounds=0
    Re-synthesizes audio for any schedule where chime or outro settings changed.
    Returns list of modified schedule IDs.
    """
    schedules = database.list_schedules(db_path=db_path, enabled_only=True)
    if not schedules:
        return []

    valid_schedules = [s for s in schedules if database.safe_parse_schedule_dt(s.get("scheduled_time")) is not None]
    if not valid_schedules:
        return []
    sorted_scheds = sorted(
        valid_schedules,
        key=lambda x: (
            database.normalize_local_naive(x["scheduled_time"]).strftime("%H:%M:%S"),
            int(x.get("queue_order") or 1),
            x["id"],
        ),
    )

    clusters: list[list[dict[str, Any]]] = []
    for s in sorted_scheds:
        s_dt = database.normalize_local_naive(s["scheduled_time"])
        s_dur = float(s.get("audio_duration") or 0.0)
        s_start_sec = s_dt.hour * 3600 + s_dt.minute * 60 + s_dt.second
        s_profile = (str(s.get("profile_name") or "").strip()) or database.DEFAULT_SCHEDULE_PROFILE

        placed = False
        for c in clusters:
            last = c[-1]
            last_profile = (str(last.get("profile_name") or "").strip()) or database.DEFAULT_SCHEDULE_PROFILE
            if s_profile != last_profile:
                continue
            last_dt = database.normalize_local_naive(last["scheduled_time"])
            last_dur = float(last.get("audio_duration") or 0.0)
            last_start_sec = last_dt.hour * 3600 + last_dt.minute * 60 + last_dt.second
            last_end_sec = last_start_sec + last_dur + CHAIN_TRANSITION_GAP_SEC

            same_minute = (s_dt.hour == last_dt.hour and s_dt.minute == last_dt.minute)
            overlaps = s_start_sec < (last_end_sec + 60.0) and (int(s.get("queue_order") or 1) > 1 or int(last.get("queue_order") or 1) > 1)

            pA = s.get("repeat_pattern", "daily")
            pB = last.get("repeat_pattern", "daily")
            pat_overlap = True
            if (pA == "weekdays" and pB == "weekends") or (pA == "weekends" and pB == "weekdays"):
                pat_overlap = False
            elif pA == "once" and pB == "once":
                if s.get("specific_date") and last.get("specific_date") and s.get("specific_date") != last.get("specific_date"):
                    pat_overlap = False

            if pat_overlap and (same_minute or overlaps):
                c.append(s)
                placed = True
                break

        if not placed:
            clusters.append([s])

    updated_ids: list[int] = []
    presets_by_id: dict[int, dict[str, Any]] = {}
    try:
        for p in database.list_presets(db_path=db_path):
            presets_by_id[int(p["id"])] = p
    except Exception:
        pass

    for cluster in clusters:
        is_chained = len(cluster) > 1
        for idx, s in enumerate(cluster):
            target_order = idx + 1
            cur_order = int(s.get("queue_order") or 1)
            pid = s.get("preset_id")
            linked_preset = presets_by_id.get(int(pid)) if pid is not None else None
            is_audio_preset = bool(linked_preset and linked_preset.get("is_audio_file"))

            if not is_chained:
                was_formerly_chained_tail = cur_order > 1
                was_formerly_chained_head = (
                    unchain_restore
                    and int(s.get("chime_rounds") or 0) > 0
                    and not bool(s.get("use_outro", 1))
                )
                if (was_formerly_chained_tail or was_formerly_chained_head) and not is_audio_preset:
                    target_chime = True
                    target_outro = True
                    target_rounds = 1
                else:
                    target_chime = bool(s.get("chime_rounds", 1) > 0 if "chime_rounds" in s else True)
                    target_outro = bool(s.get("use_outro", 1))
                    target_rounds = int(s.get("chime_rounds", 1) or 1) if target_chime else 0
            else:
                if idx == 0:
                    target_chime = True
                    target_outro = False
                    target_rounds = 1
                elif idx == len(cluster) - 1:
                    target_chime = False
                    target_outro = True
                    target_rounds = 0
                else:
                    target_chime = False
                    target_outro = False
                    target_rounds = 0

            cur_chime = bool(s.get("chime_rounds", 1) > 0 if "chime_rounds" in s else True)
            cur_outro = bool(s.get("use_outro", 1))

            settings_changed = (not is_audio_preset) and (cur_chime != target_chime or cur_outro != target_outro)
            order_changed = (cur_order != target_order)

            if settings_changed or order_changed:
                update_kwargs: dict[str, Any] = {
                    "queue_order": target_order,
                    "skip_guard": True,
                }
                if not is_audio_preset:
                    update_kwargs["chime_rounds"] = target_rounds
                    update_kwargs["use_outro"] = 1 if target_outro else 0

                if settings_changed:
                    try:
                        speed_val = s.get("speed", 1.0)
                        sp_str = f"{speed_val}x" if not str(speed_val).endswith("x") else str(speed_val)
                        resynth = tts_thai.synthesize_announcement(
                            text=s["message"],
                            voice=s.get("speaker_gender", "female"),
                            speed=sp_str,
                            use_chime=target_chime,
                            repeats=max(1, target_rounds) if target_chime else 1,
                            use_outro=target_outro,
                        )
                        update_kwargs["audio_path"] = resynth["audio_path"]
                        update_kwargs["audio_duration"] = resynth["audio_duration"]
                        update_kwargs["audio_hash"] = resynth["audio_hash"]
                        update_kwargs["is_ready"] = 1
                    except Exception as e:
                        logger.warning(f"Failed to re-synthesize chain audio for schedule {s['id']}: {e}")

                database.update_schedule(s["id"], db_path=db_path, **update_kwargs)
                updated_ids.append(s["id"])

    return updated_ids

def generate_calendar_events(
    start_date: str | None = None,
    end_date: str | None = None,
    default_days: int = 6,
) -> list[dict[str, Any]]:
    """Retrieve expanded calendar events for schedules across the given date range."""
    now = datetime.now()
    try:
        s_date = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else now.date()
    except (ValueError, TypeError):
        s_date = now.date()
    try:
        e_date = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else (s_date + timedelta(days=default_days))
    except (ValueError, TypeError):
        e_date = s_date + timedelta(days=default_days)
    if e_date < s_date:
        e_date = s_date
    elif (e_date - s_date).days > 400:
        e_date = s_date + timedelta(days=400)

    schedules = database.list_schedules()
    events = []
    curr = s_date
    while curr <= e_date:
        curr_str = curr.isoformat()
        susp = database.check_date_suspension(curr_str)
        for s in schedules:
            pat = s.get("repeat_pattern", "daily")
            match = False
            target_dt = database.safe_parse_schedule_dt(s.get("scheduled_time"))
            if target_dt is None:
                continue
            if pat == "daily":
                match = True
            elif pat == "weekdays" and curr.weekday() < 5:  # 0=Mon .. 4=Fri
                match = True
            elif pat == "weekends" and curr.weekday() >= 5:  # 5=Sat, 6=Sun
                match = True
            elif pat == "once":
                sp_date = s.get("specific_date")
                if sp_date == curr_str:
                    match = True
                elif not sp_date and target_dt.date() == curr:
                    match = True
            elif pat == "custom_days":
                raw_days = str(s.get("specific_date") or s.get("days_of_week") or "")
                days_list = {int(x.strip()) for x in raw_days.split(",") if x.strip().isdigit()}
                if curr.weekday() in days_list:
                    match = True

            if match:
                dur = float(s.get("audio_duration") or 0.0)
                occ_start = datetime.combine(curr, target_dt.time())
                occ_prewarm = occ_start - timedelta(seconds=config.PREWARM_SECONDS)
                occ_end = occ_start + timedelta(seconds=dur)
                speed_val = s.get("speed", 1.20)
                speed_str = f"{speed_val}x" if not str(speed_val).endswith("x") else str(speed_val)

                events.append({
                    "id": f"{s['id']}_{curr_str}",
                    "schedule_id": s["id"],
                    "title": s["title"],
                    "text": s.get("message", ""),
                    "message": s.get("message", ""),
                    "date": curr_str,
                    "prewarm_time": occ_prewarm.strftime("%H:%M:%S"),
                    "start_time": occ_start.strftime("%H:%M:%S"),
                    "end_time": occ_end.strftime("%H:%M:%S"),
                    "duration_sec": round(dur, 1),
                    "voice": s.get("speaker_gender", "female"),
                    "speed": speed_str,
                    "use_chime": bool(s.get("chime_rounds", 1) > 0 if "chime_rounds" in s else True),
                    "repeats": int(s.get("chime_rounds", 1) or 1),
                    "use_outro": bool(s.get("use_outro", 1)),
                    "enabled": bool(s.get("is_enabled", 1)),
                    "is_enabled": s.get("is_enabled", 1),
                    "is_suspended": bool(susp["suspended"]),
                    "suspension_reason": susp["reason"],
                    "queue_order": int(s.get("queue_order") or 1),
                    "profile_name": (str(s.get("profile_name") or "").strip()) or database.DEFAULT_SCHEDULE_PROFILE,
                    "target_nodes": s.get("target_nodes") or "",
                })
        curr += timedelta(days=1)

    events.sort(key=lambda x: (x["date"], x["start_time"], x["queue_order"]))

    date_groups: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        date_groups.setdefault(ev["date"], []).append(ev)

    for d_str, day_events in date_groups.items():
        curr_chain_time: datetime | None = None
        last_start_str = ""
        for ev in day_events:
            q_ord = ev.get("queue_order", 1)
            s_time_str = ev["start_time"]
            ev_dur = float(ev.get("duration_sec") or 0.0)
            base_dt = datetime.strptime(f"{d_str} {s_time_str}", "%Y-%m-%d %H:%M:%S")

            if q_ord == 1:
                curr_chain_time = base_dt + timedelta(seconds=ev_dur + CHAIN_TRANSITION_GAP_SEC)
                ev["estimated_actual_start_time"] = s_time_str
                ev["is_chained"] = False
            else:
                if curr_chain_time is None or s_time_str != last_start_str:
                    curr_chain_time = base_dt
                ev["estimated_actual_start_time"] = curr_chain_time.strftime("%H:%M:%S")
                ev["is_chained"] = True
                curr_chain_time = curr_chain_time + timedelta(seconds=ev_dur + CHAIN_TRANSITION_GAP_SEC)
            last_start_str = s_time_str

    return events

@app.get("/api/schedules/calendar")
async def get_schedules_calendar(start_date: str | None = None, end_date: str | None = None):
    """Retrieve expanded calendar events for schedules across the given date range."""
    return generate_calendar_events(start_date=start_date, end_date=end_date, default_days=6)

@app.get("/api/schedule-profiles")
async def get_schedule_profiles():
    """Return active schedule profile and list of available profiles (defaults + custom in DB)."""
    return {
        "active_profile": database.get_active_schedule_profile(),
        "profiles": database.list_schedule_profiles(),
    }


@app.post("/api/schedule-profiles/activate")
async def activate_schedule_profile(req: ScheduleProfileActivateRequest):
    """Switch the active schedule profile used by scheduler_engine."""
    try:
        active = database.set_active_schedule_profile(req.profile_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    database.log_audit(
        actor="web_operator",
        action="สลับโปรไฟล์ตารางเวลา (ACTIVATE_SCHEDULE_PROFILE)",
        target="schedule_profiles",
        status="SUCCESS",
        details=f"สลับโปรไฟล์ตารางเวลาเป็น '{active}'",
    )
    return {
        "success": True,
        "active_profile": active,
        "profiles": database.list_schedule_profiles(),
    }


@app.get("/api/schedules")
async def list_all_schedules():
    """List all schedules ordered chronologically."""
    return database.list_schedules()

@app.post("/api/schedules")
async def create_new_schedule(req: ScheduleCreateRequest):
    """Create a new schedule with Pre-Synthesis and Window Guard validation."""
    try:
        norm_scheduled_time = database.normalize_local_naive(req.scheduled_time).isoformat()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"รูปแบบเวลาไม่ถูกต้อง: {e}")

    source_audio_path = None
    sched_message = req.message or ""
    sched_title = req.title
    if req.preset_id:
        preset = database.get_preset(req.preset_id)
        if not preset:
            raise HTTPException(status_code=404, detail="ไม่พบพรีเซ็ตเสียงที่ระบุ")
        if preset.get("is_audio_file"):
            p_audio = preset.get("audio_path")
            if not p_audio or not Path(p_audio).is_file():
                raise HTTPException(status_code=404, detail="ไม่พบไฟล์เสียงในระบบจัดเก็บ กรุณาอัปโหลดไฟล์ใหม่")
            source_audio_path = p_audio
            sched_message = sched_message or preset.get("title") or "ประกาศไฟล์เสียง"
            sched_title = sched_title or preset.get("title")
        else:
            sched_message = sched_message or preset.get("text") or preset.get("title")

    try:
        audio_res = await asyncio.to_thread(
            tts_thai.synthesize_announcement,
            text=sched_message,
            voice=req.voice,
            speed=req.speed,
            use_chime=req.use_chime,
            repeats=req.repeats,
            use_outro=req.use_outro,
            source_audio_path=source_audio_path,
        )
    except Exception as e:
        status = 503 if "ไม่สามารถสังเคราะห์เสียงพูดได้" in str(e) else 400
        raise HTTPException(status_code=status, detail=f"ไม่สามารถสังเคราะห์ไฟล์เสียงได้: {e}")

    target_dt = database.normalize_local_naive(norm_scheduled_time)
    now = datetime.now()
    if req.repeat_pattern == "once" or not req.repeat_pattern:
        min_notice = timedelta(seconds=config.MIN_SCHEDULE_NOTICE_SECONDS)
        if target_dt < now + min_notice:
            raise HTTPException(status_code=400, detail="ไม่สามารถตั้งเวลาประกาศย้อนหลังได้ กรุณาเลือกเวลาล่วงหน้าอย่างน้อย 2 นาที")

    queue_order, chaining_info = compute_schedule_chaining(
        target_dt=target_dt,
        audio_duration=audio_res["audio_duration"],
        repeat_pattern=req.repeat_pattern,
        specific_date=req.specific_date,
        profile_name=req.profile_name,
    )

    speed_float = float(req.speed.replace("x", "")) if "x" in req.speed else 1.0
    sched_id = database.create_schedule(
        title=sched_title,
        message=sched_message,
        scheduled_time=norm_scheduled_time,
        audio_duration=audio_res["audio_duration"],
        speaker_gender=req.voice,
        speed=speed_float,
        chime_rounds=req.repeats if req.use_chime else 0,
        repeat_pattern=req.repeat_pattern,
        specific_date=req.specific_date,
        audio_path=audio_res["audio_path"],
        audio_hash=audio_res["audio_hash"],
        is_ready=1,
        is_enabled=1,
        use_outro=1 if req.use_outro else 0,
        queue_order=queue_order,
        preset_id=req.preset_id,
        auto_disable_weekly=getattr(req, "auto_disable_weekly", 1),
        auto_disable_days=getattr(req, "auto_disable_days", None),
        profile_name=req.profile_name,
        target_nodes=req.target_nodes,
        skip_guard=True,
    )

    database.log_audit(
        actor="web_operator",
        action="สร้างตารางเวลา (CREATE_SCHEDULE)",
        target=f"schedule_{sched_id}",
        status="SUCCESS",
        details=f"สร้างรายการ '{req.title}' เวลา {req.scheduled_time} (คิวที่ {queue_order})",
    )

    await asyncio.to_thread(sync_chain_chimes_and_audio)

    sched_data = database.get_schedule(sched_id)
    if sched_data:
        sched_data["chaining_info"] = chaining_info
    return sched_data

@app.put("/api/schedules/{sched_id}")
async def update_existing_schedule(sched_id: int, req: ScheduleUpdateRequest):
    """Update schedule with re-synthesis and window guard re-validation."""
    current = database.get_schedule(sched_id)
    if not current:
        raise HTTPException(status_code=404, detail="ไม่พบรายการตารางเวลาที่ระบุ")

    req_dict: dict[str, Any] = {k: v for k, v in req.model_dump().items() if v is not None}
    update_dict: dict[str, Any] = {}

    if "title" in req_dict:
        update_dict["title"] = req_dict["title"]
    if "message" in req_dict:
        update_dict["message"] = req_dict["message"]
    elif "text" in req_dict:
        update_dict["message"] = req_dict["text"]

    if "voice" in req_dict:
        update_dict["speaker_gender"] = req_dict["voice"]
    elif "speaker_gender" in req_dict:
        update_dict["speaker_gender"] = req_dict["speaker_gender"]

    if "speed" in req_dict:
        sp_raw = str(req_dict["speed"])
        update_dict["speed"] = float(sp_raw.replace("x", "")) if "x" in sp_raw else float(sp_raw)

    if "repeats" in req_dict:
        update_dict["chime_rounds"] = int(req_dict["repeats"])

    if "use_chime" in req_dict:
        if not req_dict["use_chime"]:
            update_dict["chime_rounds"] = 0
        elif update_dict.get("chime_rounds", current.get("chime_rounds", 0)) == 0:
            update_dict["chime_rounds"] = 1

    if "use_outro" in req_dict:
        update_dict["use_outro"] = 1 if req_dict["use_outro"] else 0

    if "repeat_pattern" in req_dict:
        update_dict["repeat_pattern"] = req_dict["repeat_pattern"]
    elif "recurrence" in req_dict:
        update_dict["repeat_pattern"] = req_dict["recurrence"]

    if "specific_date" in req_dict:
        update_dict["specific_date"] = req_dict["specific_date"]
    elif "target_date" in req_dict:
        update_dict["specific_date"] = req_dict["target_date"]

    if "is_enabled" in req_dict:
        update_dict["is_enabled"] = req_dict["is_enabled"]

    if "profile_name" in req_dict:
        update_dict["profile_name"] = req_dict["profile_name"]

    if "target_nodes" in req.model_fields_set:
        update_dict["target_nodes"] = req.target_nodes

    if "auto_disable_days" in req_dict:
        days_val = int(req_dict["auto_disable_days"])
        update_dict["auto_disable_days"] = days_val
        update_dict["auto_disable_weekly"] = 1 if days_val == 7 else 0
    elif "auto_disable_weekly" in req_dict:
        weekly_val = int(req_dict["auto_disable_weekly"])
        update_dict["auto_disable_weekly"] = weekly_val
        update_dict["auto_disable_days"] = 7 if weekly_val == 1 else 0

    if "preset_id" in req_dict:
        update_dict["preset_id"] = req_dict["preset_id"]
    elif "message" in req_dict or "text" in req_dict:
        update_dict["preset_id"] = None

    if "scheduled_time" in req_dict:
        try:
            update_dict["scheduled_time"] = database.normalize_local_naive(req_dict["scheduled_time"]).isoformat()
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"รูปแบบเวลาไม่ถูกต้อง: {e}")

    need_resynth = any(k in req_dict for k in ("message", "text", "voice", "speed", "use_chime", "repeats", "use_outro", "preset_id"))
    if need_resynth:
        msg = update_dict.get("message", current["message"])
        vc = update_dict.get("speaker_gender", current.get("speaker_gender", "female"))
        sp_val = update_dict.get("speed", current.get("speed", 1.20))
        sp = f"{sp_val}x" if not str(sp_val).endswith("x") else str(sp_val)
        ch_rounds = update_dict.get("chime_rounds", current.get("chime_rounds", 1))
        ch = ch_rounds > 0 if "use_chime" not in req_dict else bool(req_dict["use_chime"])
        rp = max(1, ch_rounds)
        uo = bool(update_dict.get("use_outro", current.get("use_outro", 1)))

        eff_preset_id = update_dict.get("preset_id", current.get("preset_id"))
        source_audio_path_arg: str | None = None
        if eff_preset_id is not None:
            p_obj = database.get_preset(int(eff_preset_id))
            if p_obj and p_obj.get("is_audio_file") and p_obj.get("audio_path") and Path(str(p_obj["audio_path"])).is_file():
                source_audio_path_arg = str(p_obj["audio_path"])

        try:
            audio_res = await asyncio.to_thread(
                tts_thai.synthesize_announcement,
                text=msg,
                voice=vc,
                speed=sp,
                use_chime=ch,
                repeats=rp,
                use_outro=uo,
                source_audio_path=source_audio_path_arg,
            )
            update_dict["audio_path"] = audio_res["audio_path"]
            update_dict["audio_duration"] = audio_res["audio_duration"]
            update_dict["audio_hash"] = audio_res["audio_hash"]
            update_dict["is_ready"] = 1
        except Exception as e:
            status = 503 if "ไม่สามารถสังเคราะห์เสียงพูดได้" in str(e) else 400
            raise HTTPException(status_code=status, detail=f"การปรับปรุงเสียงล้มเหลว: {e}")

    new_time = update_dict.get("scheduled_time", current["scheduled_time"])
    new_dur = update_dict.get("audio_duration", current["audio_duration"])
    new_pat = update_dict.get("repeat_pattern", current.get("repeat_pattern", "daily"))
    new_spec = update_dict.get("specific_date", current.get("specific_date"))
    target_dt = database.normalize_local_naive(new_time)

    now = datetime.now()
    if new_pat == "once":
        min_notice = timedelta(seconds=config.MIN_SCHEDULE_NOTICE_SECONDS)
        if target_dt < now + min_notice:
            raise HTTPException(status_code=400, detail="ไม่สามารถตั้งเวลาประกาศย้อนหลังได้ กรุณาเลือกเวลาล่วงหน้าอย่างน้อย 2 นาที")

    queue_order, chaining_info = compute_schedule_chaining(
        target_dt=target_dt,
        audio_duration=float(new_dur),
        repeat_pattern=new_pat,
        specific_date=new_spec,
        exclude_id=sched_id,
        profile_name=update_dict.get("profile_name", current.get("profile_name")),
    )
    update_dict["queue_order"] = queue_order

    database.update_schedule(sched_id, skip_guard=True, **update_dict)
    database.log_audit(
        actor="web_operator",
        action="อัปเดตตารางเวลา (UPDATE_SCHEDULE)",
        target=f"schedule_{sched_id}",
        status="SUCCESS",
        details=f"ปรับปรุงข้อมูลรายการ: {list(update_dict.keys())} (คิวที่ {queue_order})",
    )
    await asyncio.to_thread(sync_chain_chimes_and_audio)
    sched_data = database.get_schedule(sched_id)
    if sched_data:
        sched_data["chaining_info"] = chaining_info
    return sched_data

@app.delete("/api/schedules/{sched_id}")
async def delete_existing_schedule(sched_id: int):
    """Delete a schedule."""
    deleted = database.delete_schedule(sched_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="ไม่พบรายการตารางเวลาที่ระบุ")

    database.log_audit(
        actor="web_operator",
        action="ลบตารางเวลา (DELETE_SCHEDULE)",
        target=f"schedule_{sched_id}",
        status="SUCCESS",
        details=f"ลบรายการตารางเวลารหัส {sched_id}",
    )
    await asyncio.to_thread(sync_chain_chimes_and_audio, unchain_restore=True)
    return {"success": True, "deleted_id": sched_id}

@app.patch("/api/schedules/{sched_id}/toggle")
async def toggle_schedule_state(sched_id: int):
    """Toggle a schedule enabled/disabled state."""
    current = database.get_schedule(sched_id)
    if not current:
        raise HTTPException(status_code=404, detail="ไม่พบรายการตารางเวลา")

    new_state = 0 if current["is_enabled"] == 1 else 1
    update_kwargs: dict[str, Any] = {"is_enabled": new_state, "skip_guard": True}

    if new_state == 1:
        target_dt = database.normalize_local_naive(current["scheduled_time"])
        queue_order, _ = compute_schedule_chaining(
            target_dt=target_dt,
            audio_duration=float(current.get("audio_duration") or 0.0),
            repeat_pattern=current.get("repeat_pattern", "daily"),
            specific_date=current.get("specific_date"),
            exclude_id=sched_id,
            profile_name=current.get("profile_name"),
        )
        update_kwargs["queue_order"] = queue_order

    database.update_schedule(sched_id, **update_kwargs)

    database.log_audit(
        actor="web_operator",
        action="สลับสถานะตารางเวลา (TOGGLE_SCHEDULE)",
        target=f"schedule_{sched_id}",
        status="SUCCESS",
        details=f"เปลี่ยนสถานะรายการเป็น {'เปิดใช้งาน' if new_state else 'ปิดการใช้งาน'}",
    )
    await asyncio.to_thread(sync_chain_chimes_and_audio, unchain_restore=True)
    return database.get_schedule(sched_id)

@app.post("/api/broadcast/instant")
@app.post("/api/broadcast/now")
async def trigger_instant_broadcast(req: InstantBroadcastRequest, request: Request):
    """Trigger priority instant broadcast with safe configurable prewarm, atomic submit lock, and in-flight idempotency guard."""
    req_id = (request.headers.get("x-request-id") or "").strip() or None
    cached_resp = _get_cached_idempotent_response(req_id)
    if cached_resp is not None:
        return cached_resp

    if _broadcast_submit_lock.locked():
        raise HTTPException(
            status_code=409,
            detail=_busy_text(),
        )

    engine = scheduler_engine.get_scheduler_engine()

    async with _broadcast_submit_lock:
        cached_resp = _get_cached_idempotent_response(req_id)
        if cached_resp is not None:
            return cached_resp

        _ensure_pa_idle(engine, ignore_broadcast_submit_lock=True)
        _reserve_in_flight_request_id(req_id)
        start_epoch = engine.emergency_epoch
        broadcast_mode = req.mode or "standard"

        try:
            source_audio_path = None
            broadcast_text = req.text
            if req.preset_id:
                preset = database.get_preset(req.preset_id)
                if not preset:
                    raise HTTPException(status_code=404, detail="ไม่พบพรีเซ็ตเสียงที่ระบุ")
                if preset.get("is_audio_file"):
                    p_audio = preset.get("audio_path")
                    if not p_audio or not Path(p_audio).is_file():
                        raise HTTPException(status_code=404, detail="ไม่พบไฟล์เสียงในระบบจัดเก็บ กรุณาอัปโหลดไฟล์ใหม่")
                    source_audio_path = p_audio
                    broadcast_text = preset.get("title") or "ประกาศไฟล์เสียง"
                else:
                    broadcast_text = broadcast_text or preset.get("text") or preset.get("title")

            engine.preparing = (str(req.title or broadcast_text or "")[:60], time.monotonic())
            try:
                audio_res = await asyncio.to_thread(
                    tts_thai.synthesize_announcement,
                    text=broadcast_text,
                    voice=req.voice,
                    speed=req.speed,
                    use_chime=req.use_chime,
                    repeats=req.repeats,
                    use_outro=req.use_outro,
                    source_audio_path=source_audio_path,
                )
            except Exception as e:
                logger.error(f"Instant broadcast synthesis failed: {e}")
                status = 503 if "ไม่สามารถสังเคราะห์เสียงพูดได้" in str(e) else 400
                raise HTTPException(status_code=status, detail=f"ไม่สามารถสังเคราะห์เสียงพูดได้: {e}")
            finally:
                engine.preparing = None

            if engine.emergency_epoch != start_epoch:
                logger.warning("[INSTANT PA] Aborted before dispatch due to Emergency Stop.")
                return {
                    "success": False,
                    "aborted": True,
                    "message": "ยกเลิกการประกาศเนื่องจากมีคำสั่งหยุดฉุกเฉิน",
                }

            saved_preset_id = None
            if getattr(req, "retention", "none") in ("1_week", "1_month", "7_days", "30_days"):
                now_dt = datetime.now()
                days = 7 if ("week" in req.retention or "7" in req.retention) else 30
                expires_iso = (now_dt + timedelta(days=days)).isoformat()
                ret_label = "1_week" if days == 7 else "1_month"

                presets_dir = config.BASE_DIR / "audio_presets"
                presets_dir.mkdir(parents=True, exist_ok=True)
                preset_wav_name = f"preset_instant_{uuid.uuid4().hex[:8]}.wav"
                target_preset_wav = presets_dir / preset_wav_name
                shutil.copy2(audio_res["audio_path"], target_preset_wav)

                sp_float = float(str(req.speed).replace("x", "")) if "x" in str(req.speed) else float(req.speed)
                title_text = req.title or f"ประกาศด่วน {now_dt.strftime('%d/%m/%Y %H:%M')}"
                saved_preset_id = database.create_preset(
                    title=title_text,
                    text=broadcast_text,
                    voice=req.voice,
                    speed=sp_float,
                    use_chime=1 if req.use_chime else 0,
                    repeats=req.repeats,
                    use_outro=1 if req.use_outro else 0,
                    audio_path=str(target_preset_wav),
                    is_audio_file=1,
                    duration=audio_res.get("audio_duration", 0.0),
                    is_enabled=1,
                    retention_label=ret_label,
                    expires_at=expires_iso,
                )
                database.log_audit(
                    actor="web_operator",
                    action="บันทึกข้อความจากประกาศด่วน (SAVE_INSTANT_PRESET)",
                    target=f"preset_{saved_preset_id}",
                    status="SUCCESS",
                    details=f"บันทึกพรีเซ็ต '{title_text}' เก็บ {ret_label} หมดอายุ {expires_iso}",
                )

            dispatch_only = bool(config.load_runtime_config().get("dispatch_only", False))
            if dispatch_only:
                effective_prewarm = float(req.prewarm_seconds) if req.prewarm_seconds is not None else float(database.get_app_settings()["prewarm_seconds"])
            else:
                effective_prewarm = float(req.prewarm_seconds) if req.prewarm_seconds is not None else float(database.get_app_settings()["prewarm_seconds"])
                if gpio_relay.get_relay().is_on():
                    effective_prewarm = 0.0

            if engine.emergency_epoch != start_epoch:
                logger.warning("[INSTANT PA] Aborted right before node dispatch due to Emergency Stop.")
                return {
                    "success": False,
                    "aborted": True,
                    "message": "ยกเลิกการประกาศเนื่องจากมีคำสั่งหยุดฉุกเฉิน",
                }

            dispatched_nodes: dict[str, bool] = {}
            hub = get_node_hub()
            online_ids = hub.get_online_node_ids()
            requested_targets = database.parse_target_nodes(req.target_nodes)
            if online_ids:
                if requested_targets:
                    target_ids = [nid for nid in requested_targets if nid in online_ids]
                else:
                    disabled_ids = {n["node_id"] for n in database.list_nodes() if int(n.get("enabled", 1)) == 0}
                    target_ids = [nid for nid in online_ids if nid not in disabled_ids]
                if target_ids:
                    audio_path = Path(audio_res["audio_path"])
                    if audio_path.is_file():
                        audio_sha256 = _get_wav_sha256_fast(audio_path)
                    else:
                        raw_hash = str(audio_res.get("audio_hash") or "").strip().lower()
                        audio_sha256 = raw_hash if _SHA256_RE.fullmatch(raw_hash) else ""
                    if audio_sha256:
                        cached_target = config.AUDIO_CACHE_DIR / f"{audio_sha256}.wav"
                        if not cached_target.exists() and audio_path.is_file():
                            try:
                                config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(audio_path, cached_target)
                            except OSError as exc:
                                logger.error(f"Failed to stage audio {audio_sha256} for nodes: {exc}")
                        if cached_target.is_file():
                            asyncio.create_task(_prewarm_22k_wav_background(cached_target, audio_sha256))
                            _record_cache_meta(
                                audio_sha256,
                                title=req.title or broadcast_text,
                                preview_text=broadcast_text,
                                source="ประกาศด่วน",
                            )
                            job_id = uuid.uuid4().hex[:12]
                            dispatched_nodes = await hub.dispatch_command(
                                {
                                    "cmd": "play_now",
                                    "job_id": job_id,
                                    "sha256": audio_sha256,
                                    "audio_url": f"/api/nodes/audio/{audio_sha256}",
                                    "epoch": int(getattr(engine, "emergency_epoch", 0)),
                                    "prewarm_sec": int(effective_prewarm),
                                    "cooldown_sec": int(getattr(engine, "cooldown_seconds", 15)),
                                },
                                target_node_ids=target_ids,
                            )
                            ok_nodes = [nid for nid, ok in dispatched_nodes.items() if ok]
                            if ok_nodes:
                                hub.register_dispatched_job(
                                    job_id,
                                    ok_nodes,
                                    expected_duration_sec=float(audio_res.get("audio_duration") or 10.0) + float(effective_prewarm),
                                )

            if engine.emergency_epoch != start_epoch:
                logger.warning("[INSTANT PA] Aborted before engine task creation due to Emergency Stop.")
                return {
                    "success": False,
                    "aborted": True,
                    "message": "ยกเลิกการประกาศเนื่องจากมีคำสั่งหยุดฉุกเฉิน",
                }

            # Start engine task AFTER registering dispatched child jobs so Dispatch-Only mode
            # deterministically sees hub.has_active_broadcast() == True and holds BROADCASTING.
            asyncio.create_task(
                engine.trigger_instant_broadcast(
                    text=broadcast_text,
                    voice=req.voice,
                    speed=req.speed,
                    use_chime=req.use_chime,
                    repeats=req.repeats,
                    mode=broadcast_mode,
                    use_outro=req.use_outro,
                    override_audio_path=audio_res["audio_path"],
                    prewarm_seconds=effective_prewarm,
                    dispatched_nodes=dispatched_nodes,
                )
            )

            database.log_audit(
                actor="web_operator",
                action="ประกาศด่วน (INSTANT_BROADCAST)",
                target="AUDIO_SYSTEM",
                status="TRIGGERED",
                details=f"ส่งประกาศด่วนทันที ({effective_prewarm:.1f}s prewarm): {broadcast_text[:40]}...",
            )
            resp = {
                "success": True,
                "mode": broadcast_mode,
                "prewarm_seconds": effective_prewarm,
                "saved_preset_id": saved_preset_id,
                "dispatched_nodes": dispatched_nodes,
                "stand_in_voice": tts_thai.is_stand_in(audio_res.get("audio_path")),
                "no_speaker": dispatch_only and not any(dispatched_nodes.values()),
            }
            _store_idempotent_response(req_id, resp)
            return resp
        finally:
            _release_in_flight_request_id(req_id)

_WAV_SHA256_CACHE: dict[tuple[str, float, int], str] = {}


def _get_wav_sha256_fast(audio_path: Path) -> str:
    """RAM-cached real-content SHA-256 lookup keyed by (resolved_path, mtime_ns, size)."""
    st = audio_path.stat()
    key = (str(audio_path.resolve()), st.st_mtime_ns, st.st_size)
    hit = _WAV_SHA256_CACHE.get(key)
    if hit:
        return hit
    digest = _sha256_file_streaming(audio_path)
    if len(_WAV_SHA256_CACHE) > 256:
        _WAV_SHA256_CACHE.clear()
    _WAV_SHA256_CACHE[key] = digest
    return digest


async def _prewarm_22k_wav_background(src_wav: Path, sha256_hex: str) -> None:
    """Pre-resample 22050Hz Mono WAV in background atomically so ESP32 never reads a half-written file."""
    target_rate = int(config.load_runtime_config().get("node_audio_sample_rate", 22050))
    if target_rate <= 0:
        return
    resampled = config.AUDIO_CACHE_DIR / f"{sha256_hex}_{target_rate}.wav"
    if (resampled.is_file() and resampled.stat().st_size > 44) or not src_wav.is_file():
        return
    async with _get_resample_lock(f"{sha256_hex}_{target_rate}"):
        if resampled.is_file() and resampled.stat().st_size > 44:
            return
        tmp_out = config.AUDIO_CACHE_DIR / f".{sha256_hex}_{target_rate}_{uuid.uuid4().hex[:6]}.tmp.wav"
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src_wav), "-ar", str(target_rate), "-ac", "1", "-c:a", "pcm_s16le",
                str(tmp_out),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(proc.wait(), timeout=30)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return
            if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 44:
                tmp_out.replace(resampled)
        except Exception:
            pass
        finally:
            tmp_out.unlink(missing_ok=True)


def _get_protected_schedule_audio_names() -> tuple[set[str], set[Path]]:
    names: set[str] = set()
    paths: set[Path] = set()
    try:
        for s in database.list_schedules(enabled_only=True):
            raw_path = s.get("audio_path")
            if raw_path:
                p = Path(raw_path)
                names.add(p.name.lower())
                try:
                    paths.add(p.resolve())
                except Exception:
                    pass
    except Exception:
        pass
    return names, paths


def _is_protected_cache_file(
    file_path: Path,
    storage_meta: dict[str, dict[str, Any]],
    protected_names: set[str],
    protected_paths: set[Path],
) -> bool:
    fname_lower = file_path.name.lower()
    if (
        file_path.name == _STORAGE_META_FILE
        or file_path.name.startswith(".")
        or "chime" in fname_lower
        or "silence" in fname_lower
        or "zero_pcm" in fname_lower
    ):
        return True
    if fname_lower in protected_names:
        return True
    try:
        if file_path.resolve() in protected_paths:
            return True
    except Exception:
        pass
    fkey = f"cache/{file_path.name}"
    if (storage_meta.get(fkey) or {}).get("auto_delete", True) is False:
        return True
    return False


async def _dispatch_wav_to_online_nodes(
    wav_path: Path | str,
    engine,
    prewarm_override: int | None = None,
    target_node_ids: list[str] | None = None,
) -> dict[str, bool]:
    """Stage WAV by SHA-256 and dispatch play_now to target (or all enabled) online child nodes."""
    hub = get_node_hub()
    online_ids = hub.get_online_node_ids()
    if not online_ids:
        return {}
    requested_targets = database.parse_target_nodes(target_node_ids)
    if requested_targets:
        target_ids = [nid for nid in requested_targets if nid in online_ids]
    else:
        disabled_ids = {n["node_id"] for n in database.list_nodes() if int(n.get("enabled", 1)) == 0}
        target_ids = [nid for nid in online_ids if nid not in disabled_ids]
    if not target_ids:
        return {}
    audio_path = Path(wav_path)
    if not audio_path.is_file():
        return {}
    audio_sha256 = _get_wav_sha256_fast(audio_path)
    cached_target = config.AUDIO_CACHE_DIR / f"{audio_sha256}.wav"
    if not cached_target.exists():
        try:
            config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(audio_path, cached_target)
        except OSError as exc:
            logger.error(f"Failed to stage audio {audio_sha256} for nodes: {exc}")
            return {}
        try:
            # Keep Master SD card cache bounded (<= 200 MB, evict oldest unprotected WAVs only)
            wav_files = sorted(
                config.AUDIO_CACHE_DIR.glob("*.wav"),
                key=lambda p: p.stat().st_mtime,
            )
            total_bytes = sum(p.stat().st_size for p in wav_files)
            max_cache_bytes = 200 * 1024 * 1024
            if total_bytes > max_cache_bytes:
                s_meta = _load_storage_meta()
                prot_names, prot_paths = _get_protected_schedule_audio_names()
                for old_wav in wav_files:
                    if total_bytes <= max_cache_bytes or old_wav == cached_target:
                        break
                    if _is_protected_cache_file(old_wav, s_meta, prot_names, prot_paths):
                        continue
                    try:
                        sz = old_wav.stat().st_size
                        old_wav.unlink()
                        total_bytes -= sz
                    except OSError:
                        pass
        except OSError:
            pass
    asyncio.create_task(_prewarm_22k_wav_background(cached_target, audio_sha256))
    eff_prewarm = int(prewarm_override) if prewarm_override is not None else int(getattr(engine, "prewarm_seconds", 5))
    wav_dur_est = 10.0
    try:
        import wave as _wave
        with _wave.open(str(cached_target if cached_target.is_file() else audio_path), "rb") as _wf:
            wav_dur_est = _wf.getnframes() / float(_wf.getframerate())
    except Exception:
        pass
    job_id = uuid.uuid4().hex[:12]
    dispatched = await hub.dispatch_command(
        {
            "cmd": "play_now",
            "job_id": job_id,
            "sha256": audio_sha256,
            "audio_url": f"/api/nodes/audio/{audio_sha256}",
            "epoch": int(getattr(engine, "emergency_epoch", 0)),
            "prewarm_sec": eff_prewarm,
            "cooldown_sec": int(getattr(engine, "cooldown_seconds", 15)),
        },
        target_node_ids=target_ids,
    )
    ok_nodes = [nid for nid, ok in dispatched.items() if ok]
    if ok_nodes:
        hub.register_dispatched_job(job_id, ok_nodes, expected_duration_sec=wav_dur_est + float(eff_prewarm))
    return dispatched


@app.post("/api/broadcast/test-pa")
async def test_pa_broadcast(req: TestBroadcastPARequest, request: Request):
    """Test audio broadcast directly through PA hardware speaker (PA20/PA6 relay ON -> ALSA playback -> relay OFF).
    Does NOT write to schedules or broadcast_logs."""
    req_id = (request.headers.get("x-request-id") or "").strip() or None
    cached_resp = _get_cached_idempotent_response(req_id)
    if cached_resp is not None:
        return cached_resp
    if _pa_test_lock.locked():
        raise HTTPException(
            status_code=409,
            detail="ระบบกำลังเตรียมระบบเสียงหรือออกอากาศอยู่ กรุณารอให้จบรายการปัจจุบันก่อน",
        )
    engine = scheduler_engine.get_scheduler_engine()

    async with _pa_test_lock:
        cached_resp = _get_cached_idempotent_response(req_id)
        if cached_resp is not None:
            return cached_resp
        _ensure_pa_idle(engine, ignore_pa_test_lock=True)
        _reserve_in_flight_request_id(req_id)
        try:
            start_epoch = getattr(engine, "emergency_epoch", 0)
            source_audio = None
            broadcast_text = req.text
            if req.preset_id:
                p = database.get_preset(req.preset_id)
                if not p:
                    raise HTTPException(status_code=404, detail="ไม่พบพรีเซ็ตเสียงที่ระบุ")
                if p.get("is_audio_file"):
                    source_audio = p.get("audio_path")
                    broadcast_text = p.get("title") or "ทดสอบเสียง"
                else:
                    broadcast_text = broadcast_text or p.get("text") or p.get("title")

            if not broadcast_text and not source_audio:
                raise HTTPException(status_code=400, detail="กรุณากรอกข้อความหรือเลือกพรีเซ็ตเสียง")

            try:
                if req.preset_id and not source_audio:
                    audio_res = await preset_pregen.ensure_preset_audio_ready(
                        req.preset_id, status_callback=broadcast_preset_audio_status
                    )
                else:
                    audio_res = await asyncio.to_thread(
                        tts_thai.synthesize_announcement,
                        text=broadcast_text,
                        voice=req.voice,
                        speed=req.speed,
                        use_chime=req.use_chime,
                        repeats=req.repeats,
                        use_outro=req.use_outro,
                        source_audio_path=source_audio,
                    )
            except Exception as e:
                logger.error(f"Test PA synthesis failed: {e}")
                status = 503 if "ไม่สามารถสังเคราะห์เสียงพูดได้" in str(e) else 400
                raise HTTPException(status_code=status, detail=f"การสังเคราะห์เสียงทดสอบล้มเหลว: {e}")

            if getattr(engine, "emergency_epoch", 0) != start_epoch:
                logger.warning("[TEST PA] Aborted before playback due to Emergency Stop.")
                return {"success": False, "aborted": True, "message": "ยกเลิกการประกาศเนื่องจากมีคำสั่งหยุดฉุกเฉิน"}

            wav_path = audio_res["audio_path"]
            post_wait_sec = max(60.0, float(getattr(engine, "cooldown_seconds", 60.0)))
            dispatched_nodes = await _dispatch_wav_to_online_nodes(wav_path, engine)
            try:
                _p = Path(wav_path)
                if _p.is_file():
                    _h = _sha256_file_streaming(_p)
                    _record_cache_meta(_h, title=broadcast_text or "ทดสอบเสียง PA", preview_text=broadcast_text or "", source="ทดสอบเสียง")
            except Exception:
                pass

            if config.load_runtime_config().get("dispatch_only", False):
                resp = {
                    "success": True,
                    "message": "ส่งเสียงทดสอบไปยังตัวลูกสำเร็จ (โหมด Dispatch-Only)",
                    "audio_duration": audio_res.get("audio_duration", 0.0),
                    "dispatch_only": True,
                    "dispatched_nodes": dispatched_nodes,
                }
                _store_idempotent_response(req_id, resp)
                return resp

            relay = gpio_relay.get_relay()
            audio_drv = audio_driver.get_audio_driver()

            def _play_sync():
                if getattr(engine, "emergency_epoch", 0) != start_epoch:
                    return
                relay.cancel_auto_off_timer()
                relay.turn_on()
                audio_drv.play_wav(wav_path)
                time.sleep(0.05)
                # Wait until playback genuinely finishes (never cut off early unless emergency stop)
                while audio_drv.is_playing():
                    if getattr(engine, "emergency_epoch", 0) != start_epoch:
                        audio_drv.stop_audio()
                        relay.force_off()
                        return
                    time.sleep(0.2)

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, _play_sync)

            if getattr(engine, "emergency_epoch", 0) != start_epoch:
                return {"success": False, "aborted": True, "message": "หยุดการประกาศตามคำสั่งหยุดฉุกเฉินแล้ว"}

            global _test_pa_cooldown_seq
            _test_pa_cooldown_seq += 1
            my_cooldown_seq = _test_pa_cooldown_seq

            async def _post_test_pa_cooldown():
                """Hold relay ON for 1 minute after playback finishes, verifying audio is not playing before cut."""
                remaining = post_wait_sec
                while remaining > 0:
                    await asyncio.sleep(min(0.5, remaining))
                    if getattr(engine, "emergency_epoch", 0) != start_epoch or my_cooldown_seq != _test_pa_cooldown_seq:
                        return
                    if audio_drv.is_playing():
                        # Audio still playing: do not cut, reset 1-minute post-finish wait
                        remaining = post_wait_sec
                        continue
                    if engine.current_state != scheduler_engine.SystemState.STANDBY or not engine.broadcast_queue.empty():
                        # Another broadcast took over relay ownership; do not cut it
                        return
                    remaining = max(0.0, remaining - 0.5)
                if (
                    my_cooldown_seq == _test_pa_cooldown_seq
                    and not audio_drv.is_playing()
                    and engine.current_state == scheduler_engine.SystemState.STANDBY
                    and engine.broadcast_queue.empty()
                ):
                    relay.turn_off()

            asyncio.create_task(_post_test_pa_cooldown())

            resp = {
                "success": True,
                "message": "ทดสอบเสียงตามสาย PA สำเร็จ",
                "audio_duration": audio_res.get("audio_duration", 0.0),
            }
            _store_idempotent_response(req_id, resp)
            return resp
        finally:
            _release_in_flight_request_id(req_id)

@app.post("/api/broadcast/skip-prewarm")
async def skip_broadcast_prewarm():
    """Skip remaining prewarm countdown to broadcast immediately."""
    engine = scheduler_engine.get_scheduler_engine()
    skipped = engine.skip_prewarm()
    database.log_audit(
        actor="web_operator",
        action="ข้ามการอุ่นแอมป์ (SKIP_PREWARM)",
        target="AUDIO_SYSTEM",
        status="TRIGGERED" if skipped else "IGNORED",
        details="ผู้ใช้กดข้ามเวลานับถอยหลังอุ่นแอมป์เพื่อประกาศทันที",
    )
    return {"success": skipped, "state": engine.current_state.value}

@app.post("/api/relay/manual")
async def toggle_manual_relay(req: RelayManualRequest):
    """Manually command active GPIO relay state with confirmation logging & optional auto-off timer."""
    relay = gpio_relay.get_relay()
    if req.state:
        success = relay.turn_on()
        if success and req.auto_off_seconds > 0:
            relay.start_auto_off_timer(req.auto_off_seconds)
        elif success:
            relay.cancel_auto_off_timer()
        action_name = "เปิดรีเลย์ด้วยตนเอง (MANUAL_RELAY_ON)"
    else:
        relay.cancel_auto_off_timer()
        success = relay.turn_off()
        action_name = "ปิดรีเลย์ด้วยตนเอง (MANUAL_RELAY_OFF)"

    rb = relay.readback_status()
    verified_ok = bool(success) and bool(rb.get("ok", False)) and (
        (req.state and int(rb.get("value", 0)) == 1)
        or (not req.state and int(rb.get("value", 0)) == 0)
    )
    database.log_audit(
        actor="manual_operator",
        action=action_name,
        target=f"GPIO_{relay.pin_name}",
        status="SUCCESS" if verified_ok else "FAILED",
        details=f"สั่งงานรีเลย์ {relay.pin_name} (Pin {relay.physical_pin}) ผ่านหน้าแดชบอร์ด"
        + (f" (ตั้งเวลาปิดอัตโนมัติ {req.auto_off_seconds}s)" if req.state and req.auto_off_seconds > 0 else "")
        + (f" — {rb.get('error', 'สถานะฮาร์ดแวร์ไม่ตรงกัน')}" if not verified_ok else ""),
    )
    return {
        "success": verified_ok,
        "relay_state": rb.get("state", "ON" if relay.is_on() else "OFF"),
        "pin": rb.get("pin", relay.pin_name),
        "physical_pin": rb.get("physical_pin", relay.physical_pin),
        "readback": rb,
        "auto_off_remaining": relay.get_auto_off_remaining(),
        "error": rb.get("error") if not verified_ok else None,
    }

@app.get("/api/hardware/status")
async def get_hardware_status():
    """Get real-time status of PA6 relay, PA7 amp power sense, soundcard and 3.5mm jack."""
    monitor = hardware_monitor.get_hardware_monitor()
    return monitor.get_status()

@app.post("/api/hardware/test-relay")
async def test_hardware_relay(req: HardwareTestRelayRequest | None = None):
    """Test PA6 relay by turning it ON for the specified duration (default 3s) then turning it OFF."""
    engine = scheduler_engine.get_scheduler_engine()
    _ensure_pa_idle(engine)
    duration = req.duration if req else 3.0
    relay = gpio_relay.get_relay()
    success = False
    try:
        relay.turn_on()
        database.log_audit(
            actor="hardware_diagnostic",
            action="ทดสอบรีเลย์ (TEST_RELAY_START)",
            target=f"GPIO_{relay.pin_name}",
            status="RUNNING",
            details=f"เริ่มทดสอบเปิดรีเลย์ {relay.pin_name} นาน {duration:.1f} วินาที",
        )
        await asyncio.sleep(duration)
        success = True
    finally:
        relay.turn_off()
        database.log_audit(
            actor="hardware_diagnostic",
            action="ทดสอบรีเลย์ (TEST_RELAY_COMPLETE)",
            target=f"GPIO_{relay.pin_name}",
            status="SUCCESS" if success else "FAILED",
            details=f"สิ้นสุดการทดสอบรีเลย์ {relay.pin_name} ตัดกลับสถานะ LOW ปลอดภัย",
        )
    return {"success": success, "duration_sec": duration, "relay_state": "OFF"}

@app.post("/api/hardware/test-speaker")
async def test_hardware_speaker(req: HardwareTestSpeakerRequest | None = None):
    """Test amplifier & speakers by turning ON PA6, playing an 880Hz sine tone, and turning OFF PA6."""
    engine = scheduler_engine.get_scheduler_engine()
    _ensure_pa_idle(engine)
    duration = req.duration if req else 1.5
    freq = req.frequency if req else 880.0
    monitor = hardware_monitor.get_hardware_monitor()
    monitor.clear_cache()
    relay = gpio_relay.get_relay()

    tone_path = config.AUDIO_CACHE_DIR / f"test_tone_{int(freq)}hz_{int(round(duration * 10))}ds.wav"
    if not tone_path.exists():
        monitor.generate_test_tone_wav(tone_path, frequency=freq, duration=duration)

    success = False
    try:
        dispatched = await _dispatch_wav_to_online_nodes(tone_path, engine)
        try:
            _th = _sha256_file_streaming(tone_path)
            _record_cache_meta(_th, title=f"สัญญาณทดสอบลำโพง ({int(freq)}Hz)", preview_text=f"ทดสอบลำโพง {int(freq)}Hz ({duration:.1f} วิ)", source="ทดสอบเสียง")
        except Exception:
            pass
        database.log_audit(
            actor="hardware_diagnostic",
            action="ทดสอบลำโพง (TEST_SPEAKER_START)",
            target="AUDIO_SYSTEM",
            status="RUNNING",
            details=f"ทดสอบสัญญาณเสียง {freq:.0f}Hz นาน {duration:.1f}s",
        )
        if config.load_runtime_config().get("dispatch_only", False):
            ok_count = sum(1 for v in dispatched.values() if v)
            success = ok_count > 0
            if ok_count == 0:
                return {"success": False, "message": "ไม่พบบอร์ดลูกออนไลน์สำหรับทดสอบเสียง", "dispatched_nodes": dispatched}
            return {
                "success": True,
                "message": f"ส่งสัญญาณทดสอบ {int(freq)}Hz ไปยังบอร์ดลูก {ok_count} โซนแล้ว",
                "dispatched_nodes": dispatched,
            }

        relay.turn_on()
        await asyncio.sleep(0.1)

        if platform.system() == "Linux" and not config.SIMULATION:
            alsa_dev = engine.audio_driver.get_active_device() or "plughw:0,0"
            play_proc = await asyncio.create_subprocess_exec(
                "aplay", "-D", alsa_dev, "--", str(tone_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            play_timeout = max(10.0, float(duration) + 10.0)

            async def _wait_aplay(proc):
                try:
                    return await asyncio.wait_for(proc.communicate(), timeout=play_timeout)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise

            stdout, stderr = await _wait_aplay(play_proc)
            if play_proc.returncode != 0:
                logger.warning(f"aplay plughw:0,0 failed ({stderr.decode()}), falling back to default ALSA device")
                fallback_proc = await asyncio.create_subprocess_exec(
                    "aplay", str(tone_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout_f, stderr_f = await _wait_aplay(fallback_proc)
                success = (fallback_proc.returncode == 0)
                if not success:
                    logger.error(f"aplay fallback also failed: {stderr_f.decode()}")
            else:
                success = True
        else:
            engine.audio_driver.play_wav(str(tone_path))
            await asyncio.sleep(duration)
            success = True
    except Exception as e:
        logger.error(f"Error during speaker test: {e}")
        success = False
    finally:
        relay.turn_off()
        database.log_audit(
            actor="hardware_diagnostic",
            action="ทดสอบลำโพง (TEST_SPEAKER_COMPLETE)",
            target="AUDIO_SYSTEM",
            status="SUCCESS" if success else "FAILED",
            details=f"สิ้นสุดการทดสอบลำโพง ตัดไฟ {relay.pin_name} เรียบร้อย",
        )

    return {"success": success, "tone_freq": freq, "duration_sec": duration, "relay_state": "OFF"}

@app.get("/api/hardware/self-check")
async def hardware_self_check():
    """Run comprehensive 5-point hardware diagnostics."""
    monitor = hardware_monitor.get_hardware_monitor()
    report = monitor.self_check()
    database.log_audit(
        actor="hardware_diagnostic",
        action="ตรวจสุขภาพฮาร์ดแวร์ (SELF_CHECK)",
        target="SYSTEM_HEALTH",
        status=report["status"],
        details=f"ผลตรวจ 5 จุด: สถานะ {report['status']}",
    )
    return report

@app.post("/api/emergency-stop")
async def trigger_emergency_stop():
    engine = scheduler_engine.get_scheduler_engine()
    res = await engine.emergency_stop(actor="web_dashboard_emergency")
    dispatch_only = bool(config.load_runtime_config().get("dispatch_only", False))
    if not dispatch_only:
        gpio_relay.get_relay().force_off()
    epoch = int(getattr(engine, "emergency_epoch", 0))
    await get_node_hub().dispatch_emergency_stop(epoch)
    return {"success": res, "epoch": epoch}

@app.post("/api/time/sync")
async def sync_time_comparison(req: TimeSyncRequest):
    """Set and sync system time from World Standard Time (HTTP Date) or client browser to Orange Pi server & RTC."""
    applied = False
    sync_source = "world_http"
    try:
        use_world = (str(req.source or "").strip().lower() == "world") or not (req.client_timestamp and req.client_timestamp.strip())
        if use_world:
            sync_source = "world_http"
            applied, _ = await asyncio.to_thread(rtc_time.sync_time_from_http)
            client_dt = datetime.now()
        else:
            sync_source = "client_browser"
            client_dt = database.normalize_local_naive(req.client_timestamp.replace("Z", "+00:00"))
            applied = await asyncio.to_thread(rtc_time.set_system_and_rtc_time, client_dt)
        server_now = datetime.now()
        diff = (server_now - client_dt).total_seconds()
    except Exception as e:
        logger.error(f"Error in time sync endpoint: {e}")
        server_now = datetime.now()
        diff = 0.0

    status_str = "OK" if (applied and abs(diff) < 3.0) else ("SYNC_FAILED" if not applied else "DRIFT_DETECTED")
    return {
        "server_time": server_now.isoformat(),
        "client_time": req.client_timestamp,
        "source": sync_source,
        "diff_seconds": round(diff, 2),
        "status": status_str,
        "applied": applied,
    }

@app.get("/api/logs")
async def get_audit_logs_list(limit: int = 50, days: int = 30):
    """Retrieve audit history logs within the last N days (default 30 days)."""
    return database.get_audit_logs(limit=limit, days=days)

@app.delete("/api/logs/{log_id}")
async def delete_audit_log_endpoint(log_id: int):
    """Delete a single audit log entry by ID."""
    success = database.delete_audit_log(log_id)
    if not success:
        raise HTTPException(status_code=404, detail="ไม่พบประวัติรายการที่ระบุ")
    return {"status": "deleted", "log_id": log_id}

@app.post("/api/logs/bulk-delete")
async def bulk_delete_audit_logs(req: BulkDeleteLogsRequest):
    """Delete multiple audit log entries by their IDs."""
    if not req.ids:
        return {"status": "ok", "deleted_count": 0}
    deleted_count = database.delete_audit_logs_bulk(req.ids)
    database.log_audit(
        actor="web_operator",
        action="ลบประวัติหลายรายการ (BULK_DELETE_LOGS)",
        target="audit_logs",
        status="SUCCESS",
        details=f"ลบประวัติการประกาศจำนวน {deleted_count} รายการ",
    )
    return {"status": "ok", "deleted_count": deleted_count}

@app.get("/api/presets")
async def get_presets_list():
    """Retrieve all announcement presets from the library."""
    return [preset_pregen.verify_preset_audio_state(p) for p in database.list_presets()]

@app.post("/api/presets")
async def create_new_preset(req: PresetCreateRequest):
    """Create a new message preset in the library and pre-generate its audio in the background."""
    chime_val = 1 if req.use_chime in (True, 1) else 0
    outro_val = 1 if req.use_outro in (True, 1) else 0
    candidate = {
        "text": req.text,
        "voice": req.voice,
        "speed": float(req.speed),
        "use_chime": chime_val,
        "repeats": int(req.repeats),
        "use_outro": outro_val,
        "is_audio_file": 0,
    }
    cache_path = preset_pregen.resolve_preset_cache_path(candidate)
    initial_status = "pending"
    initial_duration = 0.0
    if cache_path and cache_path.is_file() and cache_path.stat().st_size > 10240:
        initial_status = "ready"
        try:
            with wave.open(str(cache_path), "rb") as wf:
                initial_duration = round(wf.getnframes() / float(wf.getframerate()), 2)
        except Exception:
            initial_duration = 0.0

    preset_id = database.create_preset(
        title=req.title,
        text=req.text,
        voice=req.voice,
        speed=float(req.speed),
        use_chime=chime_val,
        repeats=int(req.repeats),
        use_outro=outro_val,
        duration=initial_duration,
        audio_status=initial_status,
        audio_revision=1,
    )
    if initial_status != "ready":
        preset_pregen.enqueue_preset_pregen(preset_id, status_callback=broadcast_preset_audio_status)

    database.log_audit(
        actor="web_operator",
        action="สร้างข้อความสำเร็จรูป (CREATE_PRESET)",
        target=f"preset_{preset_id}",
        status="SUCCESS",
        details=f"บันทึกข้อความสำเร็จรูป '{req.title}'",
    )
    return database.get_preset(preset_id)

@app.put("/api/presets/{preset_id}")
async def update_existing_preset(preset_id: int, req: PresetUpdateRequest):
    """Update fields of an existing preset and pre-generate new audio if audio fields changed."""
    old_preset = database.get_preset(preset_id)
    if not old_preset:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")

    update_data = {k: v for k, v in req.model_dump().items() if v is not None}
    if "use_chime" in update_data:
        update_data["use_chime"] = 1 if update_data["use_chime"] in (True, 1) else 0
    if "use_outro" in update_data:
        update_data["use_outro"] = 1 if update_data["use_outro"] in (True, 1) else 0
    if "speed" in update_data:
        update_data["speed"] = float(update_data["speed"])
    if "repeats" in update_data:
        update_data["repeats"] = int(update_data["repeats"])

    is_audio_file = bool(old_preset.get("is_audio_file"))
    audio_fields_changed = False
    if not is_audio_file:
        for field in ("text", "voice", "speed", "use_chime", "repeats", "use_outro"):
            if field in update_data and update_data[field] != old_preset.get(field):
                audio_fields_changed = True
                break

    old_cache = preset_pregen.resolve_preset_cache_path(old_preset) if audio_fields_changed else None
    if audio_fields_changed:
        update_data["audio_revision"] = int(old_preset.get("audio_revision") or 1) + 1
        update_data["audio_status"] = "pending"
        update_data["audio_error"] = None
        update_data["duration"] = 0.0

    success = database.update_preset(preset_id, **update_data)
    if not success:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")

    if audio_fields_changed:
        new_preset = database.get_preset(preset_id)
        new_cache = preset_pregen.resolve_preset_cache_path(new_preset) if new_preset else None
        if old_cache and old_cache != new_cache and old_cache.exists():
            if not preset_pregen.is_cache_path_shared(old_cache, exclude_preset_id=preset_id):
                try:
                    old_cache.unlink()
                    logger.info(f"Invalidated old preset audio cache: {old_cache.name}")
                except Exception as e:
                    logger.warning(f"Error invalidating old preset cache: {e}")
        preset_pregen.enqueue_preset_pregen(preset_id, status_callback=broadcast_preset_audio_status)

    database.log_audit(
        actor="web_operator",
        action="อัปเดตข้อความสำเร็จรูป (UPDATE_PRESET)",
        target=f"preset_{preset_id}",
        status="SUCCESS",
        details=f"ปรับปรุงข้อความสำเร็จรูป ID {preset_id}",
    )
    return database.get_preset(preset_id)

def convert_to_standard_wav(input_path: Path, output_path: Path) -> float:
    """Convert any audio file to 44.1kHz 16-bit 2-channel Stereo WAV using centralized audio_driver."""
    return audio_driver.convert_to_standard_wav(input_path, output_path)

@app.post("/api/presets/upload")
async def upload_preset_audio(
    file: UploadFile = File(...),
    title: str = Form(...),
):
    """Upload audio file, convert to PA standard WAV (44.1kHz 16-bit Stereo), and store as preset."""
    if not title or not title.strip():
        raise HTTPException(status_code=400, detail="กรุณาระบุชื่อพรีเซ็ตเสียง")

    upload_dir = config.BASE_DIR / "audio_presets"
    upload_dir.mkdir(parents=True, exist_ok=True)

    uid = uuid.uuid4().hex[:8]
    safe_orig_name = Path(file.filename or "audio.wav").name
    safe_orig_name = re.sub(r"[^A-Za-z0-9._-]", "_", safe_orig_name)[:80] or "audio.wav"
    temp_input = upload_dir / f"temp_{uid}_{safe_orig_name}"
    target_wav = upload_dir / f"preset_{uid}.wav"
    max_upload_bytes = 50 * 1024 * 1024

    try:
        written = 0
        with open(temp_input, "wb") as buffer:
            while True:
                chunk = file.file.read(256 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_upload_bytes:
                    raise HTTPException(status_code=413, detail="ไฟล์เสียงมีขนาดเกิน 50 MB")
                buffer.write(chunk)

        duration = await audio_driver.async_convert_to_standard_wav(temp_input, target_wav)

        preset_id = database.create_preset(
            title=title.strip(),
            text="",
            voice="custom_audio",
            speed=1.0,
            use_chime=0,
            repeats=1,
            use_outro=0,
            audio_path=str(target_wav),
            is_audio_file=1,
            duration=duration,
            audio_status="ready",
        )

        database.log_audit(
            actor="web_operator",
            action="อัปโหลดไฟล์เสียงพรีเซ็ต (UPLOAD_PRESET_AUDIO)",
            target=f"preset_{preset_id}",
            status="SUCCESS",
            details=f"อัปโหลดไฟล์ '{file.filename}' บันทึกเป็น {target_wav.name} (ความยาว {duration}s)",
        )
        return database.get_preset(preset_id)
    except HTTPException:
        if target_wav.exists():
            try:
                target_wav.unlink()
            except OSError:
                pass
        raise
    except Exception as e:
        logger.error(f"Error handling preset audio upload: {e}")
        if target_wav.exists():
            try:
                target_wav.unlink()
            except OSError:
                pass
        raise HTTPException(status_code=400, detail=f"เกิดข้อผิดพลาดในการประมวลผลไฟล์เสียง: {e}")
    finally:
        if temp_input.exists():
            try:
                temp_input.unlink()
            except OSError:
                pass

@app.get("/api/presets/{preset_id}/audio")
async def get_preset_audio(preset_id: int):
    """Serve a preset audio WAV file (uploaded or pre-generated TTS) for in-browser preview."""
    preset = database.get_preset(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")

    if preset.get("is_audio_file"):
        audio_path_str = preset.get("audio_path")
        if not audio_path_str:
            raise HTTPException(status_code=404, detail="ไม่พบพาธไฟล์เสียงในระบบ")
        audio_path = Path(audio_path_str)
        if not audio_path.is_file():
            raise HTTPException(status_code=404, detail="ไม่พบไฟล์เสียงในระบบจัดเก็บ")
    else:
        try:
            res = await preset_pregen.ensure_preset_audio_ready(
                preset_id, status_callback=broadcast_preset_audio_status
            )
            audio_path = Path(res["audio_path"])
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"ไม่สามารถเตรียมไฟล์เสียงได้: {e}")

    return FileResponse(
        path=str(audio_path),
        media_type="audio/wav",
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, max-age=300",
            "Content-Encoding": "identity",
            "Accept-Ranges": "bytes",
        },
    )


@app.post("/api/presets/{preset_id}/regenerate")
async def regenerate_preset_audio(preset_id: int):
    """Retry or force re-generation of a TTS preset audio file."""
    preset = database.get_preset(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")
    if preset.get("is_audio_file"):
        return preset

    new_rev = int(preset.get("audio_revision") or 1) + 1
    database.update_preset(
        preset_id,
        audio_revision=new_rev,
        audio_status="pending",
        audio_error=None,
    )
    preset_pregen.enqueue_preset_pregen(preset_id, status_callback=broadcast_preset_audio_status)
    return database.get_preset(preset_id)

@app.patch("/api/presets/{preset_id}/toggle")
async def toggle_preset_state(preset_id: int):
    """Toggle enable/disable status of a preset."""
    updated = database.toggle_preset(preset_id)
    if not updated:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")
    status_str = "เปิดใช้งาน" if updated.get("is_enabled", 1) == 1 else "ปิดใช้งาน"
    database.log_audit(
        actor="web_operator",
        action="สลับสถานะพรีเซ็ต (TOGGLE_PRESET)",
        target=f"preset_{preset_id}",
        status="SUCCESS",
        details=f"{status_str} พรีเซ็ต '{updated.get('title')}'",
    )
    return updated

@app.delete("/api/presets/{preset_id}")
async def delete_existing_preset(preset_id: int):
    """Delete a preset by ID safely ensuring no schedule is currently bound to it."""
    in_use, ref_details = database.is_preset_in_use(preset_id)
    if in_use:
        raise HTTPException(
            status_code=400,
            detail=f"ไม่สามารถลบไฟล์เสียงได้เนื่องจากมีตารางเวลาใช้งานอยู่: {ref_details}",
        )
    preset = database.get_preset(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")

    audio_file_to_remove = None
    if preset.get("is_audio_file") and preset.get("audio_path"):
        audio_file_to_remove = preset["audio_path"]
    tts_cache_to_remove = preset_pregen.resolve_preset_cache_path(preset) if not preset.get("is_audio_file") else None

    deleted = database.delete_preset(preset_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="ไม่พบข้อความสำเร็จรูปที่ระบุ")

    if audio_file_to_remove:
        try:
            p = Path(audio_file_to_remove)
            if p.exists():
                p.unlink()
        except Exception as e:
            logger.warning(f"Failed to remove physical preset file {audio_file_to_remove}: {e}")
    elif tts_cache_to_remove and tts_cache_to_remove.exists():
        if not preset_pregen.is_cache_path_shared(tts_cache_to_remove, exclude_preset_id=preset_id):
            try:
                tts_cache_to_remove.unlink()
            except Exception as e:
                logger.warning(f"Failed to remove TTS cache {tts_cache_to_remove}: {e}")

    database.log_audit(
        actor="web_operator",
        action="ลบข้อความสำเร็จรูป (DELETE_PRESET)",
        target=f"preset_{preset_id}",
        status="SUCCESS",
        details=f"ลบพรีเซ็ต '{preset.get('title')}' เรียบร้อยแล้ว",
    )
    return {"success": True, "id": preset_id, "deleted_id": preset_id}

@app.get("/api/holidays")
async def get_holidays_list(year: int | None = None, enabled_only: bool = False):
    """Retrieve list of holidays or term breaks."""
    return database.list_holidays(year=year, enabled_only=enabled_only)

def _validate_holiday_date_range(start_date: str, end_date: str) -> tuple[str, str]:
    s_raw = str(start_date or "").strip()[:10]
    e_raw = str(end_date or "").strip()[:10]
    try:
        s_d = datetime.strptime(s_raw, "%Y-%m-%d").date()
        e_d = datetime.strptime(e_raw, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="รูปแบบวันที่วันหยุดไม่ถูกต้อง (ต้องเป็น YYYY-MM-DD ที่มีอยู่จริง)")
    if e_d < s_d:
        raise HTTPException(status_code=400, detail="วันสิ้นสุดวันหยุดต้องไม่น้อยกว่าวันเริ่มต้น")
    return s_d.isoformat(), e_d.isoformat()


@app.post("/api/holidays")
async def create_new_holiday(req: HolidayCreateRequest):
    """Create a new holiday or term break entry."""
    norm_start, norm_end = _validate_holiday_date_range(req.start_date, req.end_date)
    en_val = 1 if req.enabled in (True, 1) else 0
    rec_val = 1 if req.is_recurring in (True, 1) else 0
    h_name = req.name or req.title or ""
    holiday_id = database.create_holiday(
        name=h_name,
        start_date=norm_start,
        end_date=norm_end,
        holiday_type=req.holiday_type,
        enabled=en_val,
        is_recurring=rec_val,
    )
    rec_label = "ใช้ทุกปี" if rec_val == 1 else "เฉพาะปีนี้"
    database.log_audit(
        actor="web_operator",
        action="เพิ่มวันหยุด/ปิดเทอม (CREATE_HOLIDAY)",
        target=f"holiday_{holiday_id}",
        status="SUCCESS",
        details=f"เพิ่มวันหยุด '{h_name}' [{norm_start} ถึง {norm_end}] ({rec_label})",
    )
    return database.get_holiday(holiday_id)

@app.put("/api/holidays/{holiday_id}")
async def update_existing_holiday(holiday_id: int, req: HolidayUpdateRequest):
    """Update an existing holiday or term break entry."""
    existing = database.get_holiday(holiday_id)
    if not existing:
        raise HTTPException(status_code=404, detail="ไม่พบวันหยุดที่ระบุ")
    payload = req.model_dump(exclude_unset=True)
    if "title" in payload and "name" not in payload:
        payload["name"] = payload.pop("title")
    if "start_date" in payload or "end_date" in payload:
        cand_start = payload.get("start_date", existing.get("start_date", ""))
        cand_end = payload.get("end_date", existing.get("end_date", ""))
        norm_start, norm_end = _validate_holiday_date_range(cand_start, cand_end)
        if "start_date" in payload:
            payload["start_date"] = norm_start
        if "end_date" in payload:
            payload["end_date"] = norm_end
    if "enabled" in payload:
        payload["enabled"] = 1 if payload["enabled"] in (True, 1) else 0
    if "is_recurring" in payload:
        payload["is_recurring"] = 1 if payload["is_recurring"] in (True, 1) else 0
    if payload:
        database.update_holiday(holiday_id, **payload)
    updated = database.get_holiday(holiday_id)
    database.log_audit(
        actor="web_operator",
        action="แก้ไขวันหยุด/ปิดเทอม (UPDATE_HOLIDAY)",
        target=f"holiday_{holiday_id}",
        status="SUCCESS",
        details=f"แก้ไขวันหยุด '{(updated or existing).get('name')}'",
    )
    return updated

@app.patch("/api/holidays/{holiday_id}/toggle")
async def toggle_existing_holiday(holiday_id: int):
    """Toggle enabled status of a holiday or term break."""
    holiday = database.toggle_holiday(holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="ไม่พบวันหยุดที่ระบุ")

    st_text = "เปิดใช้งาน" if holiday["enabled"] == 1 else "ปิดการใช้งาน"
    database.log_audit(
        actor="web_operator",
        action="สลับสถานะวันหยุด (TOGGLE_HOLIDAY)",
        target=f"holiday_{holiday_id}",
        status="SUCCESS",
        details=f"เปลี่ยนสถานะวันหยุด '{holiday['name']}' เป็น {st_text}",
    )
    return holiday

@app.patch("/api/holidays/{holiday_id}/recurring")
async def toggle_holiday_recurring_status(holiday_id: int):
    """Toggle recurring status (is_recurring) of a holiday or term break."""
    holiday = database.toggle_holiday_recurring(holiday_id)
    if not holiday:
        raise HTTPException(status_code=404, detail="ไม่พบวันหยุดที่ระบุ")

    st_text = "ใช้ทุกปี (ประจำปี)" if holiday["is_recurring"] == 1 else "เฉพาะปีนี้"
    database.log_audit(
        actor="web_operator",
        action="สลับรอบการใช้งานวันหยุด (TOGGLE_HOLIDAY_RECURRING)",
        target=f"holiday_{holiday_id}",
        status="SUCCESS",
        details=f"เปลี่ยนรอบการใช้งานวันหยุด '{holiday['name']}' เป็น {st_text}",
    )
    return holiday

@app.delete("/api/holidays/{holiday_id}")
async def delete_existing_holiday(holiday_id: int):
    """Delete a holiday or term break by ID."""
    deleted = database.delete_holiday(holiday_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="ไม่พบวันหยุดที่ระบุ")

    database.log_audit(
        actor="web_operator",
        action="ลบวันหยุด (DELETE_HOLIDAY)",
        target=f"holiday_{holiday_id}",
        status="SUCCESS",
        details=f"ลบวันหยุด ID {holiday_id}",
    )
    return {"success": True, "deleted_id": holiday_id}

@app.get("/api/system/pause")
async def get_system_pause_status():
    """Get current master pause status."""
    return {"paused": database.get_master_pause()}

@app.post("/api/system/pause")
async def set_system_pause_status(req: SystemPauseRequest):
    """Toggle or set master pause mode (idempotent)."""
    if database.get_master_pause() == req.paused:
        return {"paused": req.paused, "unchanged": True}
    database.set_master_pause(req.paused)
    return {"paused": req.paused, "unchanged": False}


@app.get("/api/system/gpio-profiles")
async def get_system_gpio_profiles():
    """Return available safe GPIO profiles and reserved system pins."""
    return {
        "profiles": list(config.GPIO_PROFILES.values()),
        "reserved": sorted(config.RESERVED_PINS),
    }


@app.post("/api/hardware/lighting-relay")
async def control_lighting_relay(req: LightingRelayRequest):
    """Control relay via Dual-Owner Reference Arbiter for the 2-button lighting system."""
    relay = gpio_relay.get_relay()
    res = relay.set_lighting_active(req.active)
    database.log_audit(
        actor=req.source or "lighting",
        action="สั่งงานรีเลย์ระบบไฟ (LIGHTING_RELAY)",
        target=f"GPIO_{relay.pin_name}",
        status="BLOCKED_BY_PA" if res.get("blocked_by_pa") else ("SUCCESS" if res.get("ok") else "FAILED"),
        details=(
            f"active={req.active}, relay_on={res.get('relay_on')}, "
            f"pa_active={res.get('pa_active')}, lighting_active={res.get('lighting_active')}"
        ),
    )
    return {
        "ok": bool(res.get("ok", False)),
        "relay_on": bool(res.get("relay_on", False)),
        "pa_active": bool(res.get("pa_active", False)),
        "lighting_active": bool(res.get("lighting_active", False)),
        "blocked_by_pa": bool(res.get("blocked_by_pa", False)),
        "pin": str(res.get("pin", relay.pin_name)),
        "physical_pin": int(res.get("physical_pin", relay.physical_pin)),
    }


_RECENT_REQUEST_IDS: dict[str, tuple[float, dict[str, Any]]] = {}
_REQUEST_ID_TTL_SEC = 10.0
_CACHE_DEFAULT_TTL_DAYS = 30
_STORAGE_META_FILE = "_metadata.json"


def _storage_meta_path() -> Path:
    return config.AUDIO_CACHE_DIR / _STORAGE_META_FILE


def _load_storage_meta() -> dict[str, dict[str, Any]]:
    p = _storage_meta_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_storage_meta(meta: dict[str, dict[str, Any]]) -> None:
    try:
        config.AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        meta_path = _storage_meta_path()
        tmp_path = meta_path.with_name(f"{meta_path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(meta_path)
    except OSError:
        pass


def _record_cache_meta(
    sha256_hex: str,
    title: str,
    preview_text: str = "",
    source: str = "ประกาศด่วน",
) -> None:
    if not sha256_hex:
        return
    meta = _load_storage_meta()
    now_iso = datetime.now().isoformat(timespec="seconds")
    clean_title = (title or preview_text or "เสียงประกาศ").strip()[:80]
    clean_preview = (preview_text or title or "").strip()[:120]
    for fname in (f"{sha256_hex}.wav", f"{sha256_hex}_22050.wav"):
        key = f"cache/{fname}"
        existing = meta.get(key) or {}
        meta[key] = {
            "title": clean_title,
            "preview_text": clean_preview,
            "source": source,
            "created_at": existing.get("created_at") or now_iso,
            "last_used_at": now_iso,
            "use_count": int(existing.get("use_count", 0)) + 1,
            "auto_delete": bool(existing.get("auto_delete", True)),
            "ttl_days": int(existing.get("ttl_days", _CACHE_DEFAULT_TTL_DAYS)),
        }
    _save_storage_meta(meta)


def _format_thai_age(dt_val: datetime, now_dt: datetime) -> str:
    sec = max(0, int((now_dt - dt_val).total_seconds()))
    if sec < 60:
        return "เมื่อสักครู่"
    if sec < 3600:
        return f"{sec // 60} นาทีที่แล้ว"
    if sec < 86400:
        return f"{sec // 3600} ชม. ที่แล้ว"
    return f"{sec // 86400} วันที่แล้ว"


def _prune_recent_request_ids(now_ts: float) -> None:
    expired = [k for k, (ts, _) in _RECENT_REQUEST_IDS.items() if (now_ts - ts) > _REQUEST_ID_TTL_SEC]
    for k in expired:
        _RECENT_REQUEST_IDS.pop(k, None)


def _get_cached_idempotent_response(req_id: str | None) -> dict[str, Any] | None:
    if not req_id:
        return None
    now_ts = time.time()
    _prune_recent_request_ids(now_ts)
    hit = _RECENT_REQUEST_IDS.get(req_id)
    if hit:
        if hit[1] == "in_progress":
            raise HTTPException(
                status_code=409,
                detail="คำขอประกาศนี้กำลังดำเนินการอยู่ กรุณารอสักครู่",
            )
        return {**hit[1], "deduplicated": True}
    return None


def _reserve_in_flight_request_id(req_id: str | None) -> None:
    if not req_id:
        return
    now_ts = time.time()
    _prune_recent_request_ids(now_ts)
    _RECENT_REQUEST_IDS[req_id] = (now_ts, "in_progress")


def _release_in_flight_request_id(req_id: str | None) -> None:
    if not req_id:
        return
    hit = _RECENT_REQUEST_IDS.get(req_id)
    if hit and hit[1] == "in_progress":
        _RECENT_REQUEST_IDS.pop(req_id, None)


def _store_idempotent_response(req_id: str | None, payload: dict[str, Any]) -> None:
    if not req_id:
        return
    now_ts = time.time()
    _prune_recent_request_ids(now_ts)
    _RECENT_REQUEST_IDS[req_id] = (now_ts, dict(payload))


@app.get("/api/system/storage")
async def get_system_storage():
    """Return real disk usage, cache/preset breakdown, and file lifecycle list with days remaining."""
    usage = shutil.disk_usage(config.BASE_DIR)
    total_mb = round(usage.total / (1024 * 1024), 1)
    used_mb = round(usage.used / (1024 * 1024), 1)
    free_mb = round(usage.free / (1024 * 1024), 1)
    used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total > 0 else 0.0

    now_dt = datetime.now()
    presets_by_name: dict[str, dict[str, Any]] = {}
    try:
        for p in database.list_presets():
            ap = str(p.get("audio_path") or "").strip()
            if ap:
                presets_by_name[Path(ap).name] = p
    except Exception:
        pass

    files_out: list[dict[str, Any]] = []
    cache_bytes = 0
    cache_count = 0
    presets_bytes = 0
    presets_count = 0
    expiring_count = 0
    storage_meta = _load_storage_meta()

    # 1. Audio Cache directory (auto-evicted > 200 MB unless locked by user)
    if config.AUDIO_CACHE_DIR.is_dir():
        cache_entries = []
        for f in config.AUDIO_CACHE_DIR.glob("*"):
            if f.is_file() and f.name != _STORAGE_META_FILE:
                try:
                    cache_entries.append((f, f.stat()))
                except OSError:
                    continue
        cache_entries.sort(key=lambda pair: pair[1].st_mtime, reverse=True)
        for f, st in cache_entries:
            cache_bytes += st.st_size
            cache_count += 1
            file_key = f"cache/{f.name}"
            base_hash = f.stem.replace("_22050", "")
            m = storage_meta.get(file_key) or storage_meta.get(f"cache/{base_hash}.wav") or {}
            created_dt = datetime.fromtimestamp(st.st_mtime)
            auto_del = bool(m.get("auto_delete", True))
            ttl_days = int(m.get("ttl_days", _CACHE_DEFAULT_TTL_DAYS))
            age_days = max(0, int((now_dt - created_dt).total_seconds() // 86400))
            days_rem: int | None = max(0, ttl_days - age_days) if auto_del else None
            is_22k = f.name.endswith("_22050.wav")
            default_title = "เสียงสตรีม ESP32 (22kHz)" if is_22k else "เสียงแคชต้นฉบับ (44kHz)"
            title = str(m.get("title") or default_title)
            if is_22k and m.get("title") and "(22kHz)" not in title:
                title = f"{title} (ESP32)"
            use_count = int(m.get("use_count", 0))
            source_lbl = str(m.get("source") or ("สตรีมบอร์ดลูก" if is_22k else "แคชระบบ"))
            usage_lbl = f"ใช้แล้ว {use_count} ครั้ง" if use_count > 0 else "พร้อมใช้งาน (แคช)"
            ret_label = (
                f"ลบอัตโนมัติใน {days_rem} วัน" if (auto_del and days_rem is not None) else "ล็อกถาวร (ปิดการลบ)"
            )
            files_out.append({
                "file_key": file_key,
                "name": f.name,
                "title": title,
                "preview_text": str(m.get("preview_text") or ""),
                "source_label": source_lbl,
                "usage_label": usage_lbl,
                "age_label": _format_thai_age(created_dt, now_dt),
                "category": "cache",
                "size_kb": round(st.st_size / 1024.0, 1),
                "created_at": created_dt.isoformat(timespec="seconds"),
                "expires_at": (created_dt + timedelta(days=ttl_days)).isoformat(timespec="seconds") if auto_del else None,
                "days_remaining": days_rem,
                "auto_delete": auto_del,
                "retention_label": ret_label,
                "deletable": True,
            })

    # 2. Audio Presets directory (permanent or 7/30-day retention)
    presets_dir = config.BASE_DIR / "audio_presets"
    if presets_dir.is_dir():
        preset_entries = []
        for f in presets_dir.glob("*"):
            if f.is_file():
                try:
                    preset_entries.append((f, f.stat()))
                except OSError:
                    continue
        preset_entries.sort(key=lambda pair: pair[1].st_mtime, reverse=True)
        for f, st in preset_entries:
            presets_bytes += st.st_size
            presets_count += 1
            file_key = f"presets/{f.name}"
            meta = presets_by_name.get(f.name) or {}
            sm = storage_meta.get(file_key) or {}
            created_dt = datetime.fromtimestamp(st.st_mtime)
            exp_iso = meta.get("expires_at")
            auto_del = bool(sm.get("auto_delete", bool(exp_iso)))
            days_rem = None
            ret_label = "ล็อกถาวร (ปิดการลบ)"
            cat = "preset_permanent"
            if exp_iso and auto_del:
                try:
                    exp_dt = datetime.fromisoformat(str(exp_iso).replace("Z", "+00:00")).replace(tzinfo=None)
                    delta_days = int((exp_dt - now_dt).total_seconds() // 86400) + 1
                    days_rem = max(0, delta_days)
                    cat = "preset_temp"
                    expiring_count += 1
                    ret_label = f"ลบอัตโนมัติใน {days_rem} วัน" if days_rem > 0 else "หมดอายุ (รอลบ)"
                except Exception:
                    pass
            files_out.append({
                "file_key": file_key,
                "name": f.name,
                "title": str(meta.get("title") or f.name),
                "preview_text": str(meta.get("text") or ""),
                "source_label": "คลังพรีเซ็ตเสียง",
                "usage_label": "บันทึกในคลังข้อความ",
                "age_label": _format_thai_age(created_dt, now_dt),
                "category": cat,
                "size_kb": round(st.st_size / 1024.0, 1),
                "created_at": created_dt.isoformat(timespec="seconds"),
                "expires_at": exp_iso if auto_del else None,
                "days_remaining": days_rem,
                "auto_delete": auto_del,
                "retention_label": ret_label,
                "deletable": True,
            })

    return {
        "disk": {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "free_mb": free_mb,
            "used_pct": used_pct,
        },
        "summary": {
            "cache_mb": round(cache_bytes / (1024 * 1024), 2),
            "cache_count": cache_count,
            "cache_limit_mb": 200,
            "presets_mb": round(presets_bytes / (1024 * 1024), 2),
            "presets_count": presets_count,
            "expiring_count": expiring_count,
        },
        "files": files_out[:200],
    }


@app.post("/api/system/storage/delete")
async def delete_system_storage_file(body: dict[str, Any]):
    """Safely delete a single file inside audio_cache/ or audio_presets/ to free disk space."""
    file_key = str(body.get("file_key") or "").strip().replace("\\", "/")
    if "/" not in file_key or ".." in file_key:
        raise HTTPException(status_code=400, detail="ชื่อไฟล์ไม่ถูกต้อง")
    scope, fname = file_key.split("/", 1)
    if "/" in fname or not fname:
        raise HTTPException(status_code=400, detail="ไม่อนุญาตให้เข้าถึงโฟลเดอร์ย่อย")
    if scope == "cache":
        target = (config.AUDIO_CACHE_DIR / fname).resolve()
        allowed_root = config.AUDIO_CACHE_DIR.resolve()
    elif scope == "presets":
        allowed_root = (config.BASE_DIR / "audio_presets").resolve()
        target = (allowed_root / fname).resolve()
    else:
        raise HTTPException(status_code=400, detail="หมวดหมู่ไฟล์ไม่ถูกต้อง")
    if allowed_root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์ที่ต้องการลบ")
    low_name = target.name.lower()
    if scope == "cache" and (
        low_name == _STORAGE_META_FILE.lower()
        or "chime" in low_name
        or "silence" in low_name
        or "zero_pcm" in low_name
    ):
        raise HTTPException(status_code=403, detail="ไม่อนุญาตให้ลบไฟล์ระบบ (chime / metadata)")
    prot_names, prot_paths = _get_protected_schedule_audio_names()
    if low_name in prot_names or target in prot_paths:
        raise HTTPException(status_code=409, detail="ไฟล์เสียงนี้ยังถูกใช้งานอยู่ในตารางประกาศ")
    freed_kb = round(target.stat().st_size / 1024.0, 1)
    target.unlink()
    return {"success": True, "deleted": file_key, "freed_kb": freed_kb}


@app.post("/api/system/storage/toggle-lock")
async def toggle_storage_auto_delete(body: dict[str, Any]):
    """Toggle auto-delete on/off for a specific cached/preset file."""
    file_key = str(body.get("file_key") or "").strip().replace("\\", "/")
    if "/" not in file_key or ".." in file_key:
        raise HTTPException(status_code=400, detail="ชื่อไฟล์ไม่ถูกต้อง")
    scope, fname = file_key.split("/", 1)
    if scope not in ("cache", "presets") or "/" in fname or not fname:
        raise HTTPException(status_code=400, detail="หมวดหมู่หรือชื่อไฟล์ไม่ถูกต้อง")
    auto_delete = bool(body.get("auto_delete", True))
    meta = _load_storage_meta()
    entry = meta.get(file_key) or {}
    entry["auto_delete"] = auto_delete
    if "ttl_days" not in entry:
        entry["ttl_days"] = _CACHE_DEFAULT_TTL_DAYS
    meta[file_key] = entry
    _save_storage_meta(meta)
    return {"success": True, "file_key": file_key, "auto_delete": auto_delete}


@app.post("/api/system/storage/prune")
async def prune_system_storage(body: dict[str, Any] | None = None):
    """Prune unlocked TTS audio cache or expired temporary files to free disk space immediately."""
    mode = str((body or {}).get("mode") or "cache").strip().lower()
    deleted_count = 0
    skipped_locked = 0
    freed_bytes = 0
    meta = _load_storage_meta()
    if mode in ("cache", "all") and config.AUDIO_CACHE_DIR.is_dir():
        prot_names, prot_paths = _get_protected_schedule_audio_names()
        for f in config.AUDIO_CACHE_DIR.glob("*"):
            if not f.is_file() or f.name == _STORAGE_META_FILE:
                continue
            fkey = f"cache/{f.name}"
            if _is_protected_cache_file(f, meta, prot_names, prot_paths):
                skipped_locked += 1
                continue
            try:
                freed_bytes += f.stat().st_size
                f.unlink()
                meta.pop(fkey, None)
                deleted_count += 1
            except OSError:
                pass
        _save_storage_meta(meta)
    if mode in ("expired", "all"):
        now_dt = datetime.now()
        try:
            for p in database.list_presets():
                exp_iso = p.get("expires_at")
                if not exp_iso:
                    continue
                ap = Path(str(p.get("audio_path") or ""))
                if (meta.get(f"presets/{ap.name}") or {}).get("auto_delete", True) is False:
                    skipped_locked += 1
                    continue
                exp_dt = datetime.fromisoformat(str(exp_iso).replace("Z", "+00:00")).replace(tzinfo=None)
                if exp_dt <= now_dt:
                    in_use, _ = database.is_preset_in_use(int(p["id"]))
                    if in_use:
                        skipped_locked += 1
                        continue
                    if ap.is_file():
                        freed_bytes += ap.stat().st_size
                        ap.unlink()
                    database.delete_preset(int(p["id"]))
                    deleted_count += 1
        except Exception:
            pass
    return {
        "success": True,
        "mode": mode,
        "deleted_count": deleted_count,
        "skipped_locked": skipped_locked,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
    }


@app.post("/api/nodes/batch-config")
async def push_batch_node_config(body: dict[str, Any]):
    """Push runtime configuration (e.g. new master_host / node_token) to multiple or all online child nodes."""
    hub = get_node_hub()
    if str(body.get("master_host") or "").strip() == "192.168.100.254" or str(body.get("static_ip") or "").strip() == "192.168.100.254":
        raise HTTPException(status_code=403, detail="ไม่อนุญาตให้ชี้หรือตั้งค่า IP บอร์ดผลิตจริง (192.168.100.254)")
    raw_targets = body.get("node_ids")
    if isinstance(raw_targets, list) and raw_targets:
        target_ids = [str(n).strip() for n in raw_targets if str(n).strip()]
    else:
        target_ids = hub.get_online_node_ids()
    if not target_ids:
        raise HTTPException(status_code=404, detail="ไม่พบบอร์ดลูกที่ออนไลน์อยู่")
    ip_mode = str(body.get("ip_mode") or "").strip().lower()
    if len(target_ids) > 1 and (ip_mode == "static" or str(body.get("static_ip") or "").strip()):
        raise HTTPException(
            status_code=409,
            detail="ไม่อนุญาตให้ตั้งค่า IP คงที่เดียวกันพร้อมกันหลายบอร์ดลูก (จะทำให้ IP ชนกัน) กรุณาใช้ DHCP หรือตั้งทีละบอร์ด",
        )
    patch = {}
    for k, v in body.items():
        if k in ("node_ids", "cmd") or v is None:
            continue
        if isinstance(v, str) and not v.strip():
            if k == "static_ip" and ip_mode == "dhcp":
                patch[k] = ""
            continue
        patch[k] = v
    cmd_name = "update_network" if ip_mode in ("dhcp", "static") else "update_config"
    payload = {**patch, "cmd": cmd_name}
    dispatched = await hub.dispatch_command(payload, target_node_ids=target_ids)
    ok_count = sum(1 for v in dispatched.values() if v)
    database.log_audit(
        actor="web_operator",
        action="BATCH_NODE_CONFIG",
        target="ALL_NODES",
        status="SUCCESS" if ok_count > 0 else "OFFLINE",
        details=f"cmd={cmd_name}, ok={ok_count}/{len(target_ids)}",
    )
    return {
        "success": ok_count > 0,
        "cmd": cmd_name,
        "dispatched": dispatched,
        "ok_count": ok_count,
        "total_count": len(target_ids),
    }


_REMOTE_SHARE_CACHE: tuple[float, dict[str, Any]] | None = None


def _clean_host_only(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    txt = re.sub(r"^(?:https?|wss?)://", "", txt, flags=re.IGNORECASE)
    txt = txt.split("/", 1)[0].split(":", 1)[0].strip()
    return txt


def _sanitize_and_validate_wifi_profiles(raw_profiles: Any) -> list[dict[str, Any]]:
    """Validate up to 4 ESP32 Wi-Fi+Master profiles, stripping :port and blocking protected board IP."""
    if not isinstance(raw_profiles, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_profiles[:4]:
        if not isinstance(item, dict):
            continue
        ssid = str(item.get("ssid") or "").strip()
        if not ssid or ssid in seen:
            continue
        mhost = _clean_host_only(item.get("master_host"))
        if mhost == "192.168.100.254":
            raise HTTPException(
                status_code=403,
                detail="ไม่อนุญาตให้ใช้ IP บอร์ดผลิตจริง (192.168.100.254) ใน wifi_profiles",
            )
        wpass = str(item.get("pass") or item.get("wifi_pass") or "")
        if 0 < len(wpass) < 8:
            raise HTTPException(
                status_code=400,
                detail=f"รหัสผ่าน Wi-Fi '{ssid}' ต้องยาวอย่างน้อย 8 ตัวอักษร (WPA2/WPA3)",
            )
        try:
            mport = int(item.get("master_port") or 8000)
        except (TypeError, ValueError):
            mport = 8000
        if mport < 1 or mport > 65535:
            mport = 8000
        entry: dict[str, Any] = {
            "ssid": ssid,
            "master_host": mhost,
            "master_port": mport,
        }
        if "pass" in item or "wifi_pass" in item:
            entry["pass"] = wpass
        cleaned.append(entry)
        seen.add(ssid)
    return cleaned


def _collect_network_remote_share_snapshot() -> dict[str, Any]:
    """Collect active Wi-Fi SSID, LAN IP/URL, saved Wi-Fi list, and live Tailscale Funnel status (no secrets)."""
    import socket
    import subprocess

    active_ssid = ""
    saved_wifis: list[dict[str, Any]] = []
    lan_ip = ""
    tailscale_online = False
    tailscale_dns = ""
    funnel_active = False
    funnel_url = ""

    # 1. Detect primary LAN IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            lan_ip = str(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        lan_ip = config.OPI_WIFI_IP or config.OPI_LAN_IP or "127.0.0.1"

    # 2. Detect active SSID & saved Wi-Fi list
    if os.name == "nt":
        try:
            r = subprocess.run(
                ["netsh", "wlan", "show", "interfaces"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if r.returncode == 0:
                for ln in r.stdout.splitlines():
                    m = re.match(r"^\s*SSID\s*:\s*(.+)$", ln)
                    if m and m.group(1).strip():
                        active_ssid = m.group(1).strip()
                        break
        except Exception:
            pass
    else:
        try:
            r1 = subprocess.run(
                ["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"],
                capture_output=True, text=True, timeout=4, check=False,
            )
            if r1.returncode == 0:
                for ln in r1.stdout.splitlines():
                    if ln.startswith("yes:"):
                        active_ssid = ln.split(":", 1)[1].strip()
                        break
            r2 = subprocess.run(
                ["nmcli", "-t", "-f", "NAME,TYPE,AUTOCONNECT,AUTOCONNECT-PRIORITY,DEVICE", "con", "show"],
                capture_output=True, text=True, timeout=4, check=False,
            )
            if r2.returncode == 0:
                for ln in r2.stdout.splitlines():
                    parts = ln.split(":")
                    if len(parts) >= 5 and parts[1] == "802-11-wireless":
                        try:
                            prio = int(parts[3] or 0)
                        except ValueError:
                            prio = 0
                        dev = parts[4].strip()
                        saved_wifis.append({
                            "name": parts[0].strip(),
                            "priority": prio,
                            "active": bool(dev and dev != "--"),
                        })
                saved_wifis.sort(key=lambda x: (not x["active"], -x["priority"], x["name"].lower()))
        except Exception:
            pass

    # 3. Detect real Tailscale status & Funnel status
    try:
        ts_st = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True, text=True, timeout=4, check=False,
        )
        if ts_st.returncode == 0 and ts_st.stdout.strip():
            d = json.loads(ts_st.stdout)
            self_info = d.get("Self") or {}
            tailscale_online = bool(self_info.get("Online")) and d.get("BackendState") == "Running"
            tailscale_dns = str(self_info.get("DNSName") or "").rstrip(".")
    except Exception:
        pass

    if tailscale_dns:
        try:
            fn_st = subprocess.run(
                ["tailscale", "funnel", "status"],
                capture_output=True, text=True, timeout=4, check=False,
            )
            txt = (fn_st.stdout or "") + "\n" + (fn_st.stderr or "")
            if fn_st.returncode == 0 and "funnel on" in txt.lower() and "8000" in txt:
                funnel_active = True
                funnel_url = f"https://{tailscale_dns}"
        except Exception:
            pass

    lan_url = f"http://{lan_ip}:8000" if lan_ip else ""
    return {
        "active_ssid": active_ssid,
        "lan_ip": lan_ip,
        "lan_url": lan_url,
        "saved_wifis": saved_wifis,
        "tailscale_online": tailscale_online,
        "tailscale_dns": tailscale_dns,
        "funnel_active": funnel_active,
        "funnel_url": funnel_url,
        "share_url": funnel_url or lan_url,
    }


@app.get("/api/network/remote-share")
async def get_network_remote_share(refresh: bool = False):
    """Return active Wi-Fi, LAN URL, saved Wi-Fi list, and verified Tailscale Funnel remote share URL."""
    global _REMOTE_SHARE_CACHE
    now_m = time.monotonic()
    if not refresh and _REMOTE_SHARE_CACHE is not None and (now_m - _REMOTE_SHARE_CACHE[0]) < 5.0:
        return dict(_REMOTE_SHARE_CACHE[1])
    snap = await asyncio.to_thread(_collect_network_remote_share_snapshot)
    _REMOTE_SHARE_CACHE = (now_m, snap)
    return dict(snap)


app.include_router(device_routes.build_router(get_network_remote_share))
app.include_router(
    code_page.build(
        code_page.busy_check(lambda: _ensure_pa_idle(scheduler_engine.get_scheduler_engine()), generate_calendar_events)
    )
)


def _require_node_support(node_id: str, command: str) -> None:
    """Refuse a command the connected board would silently ignore."""
    if not device_catalog.supports(get_node_hub().get_metadata(node_id), command):
        raise HTTPException(
            status_code=409,
            detail=f"โปรแกรมบนบอร์ด {node_id} ไม่รองรับคำสั่งนี้ หากเป็นบอร์ด Pi รุ่นเก่า ให้ติดตั้งโปรแกรมบอร์ดลูกใหม่",
        )


@app.post("/api/nodes/{node_id}/wifi-mode")
async def set_node_wifi_mode(node_id: str, body: dict[str, Any]):
    """Switch an online ESP32-C3 child node between 'auto' and 'manual' Wi-Fi pinning (+ optional 4-slot wifi_profiles)."""
    hub = get_node_hub()
    wifi_mode = str(body.get("wifi_mode") or "auto").strip().lower()
    if wifi_mode not in ("auto", "manual"):
        raise HTTPException(status_code=400, detail="wifi_mode ต้องเป็น 'auto' หรือ 'manual'")
    preferred_ssid = str(body.get("preferred_ssid") or "").strip()
    if wifi_mode == "manual" and not preferred_ssid:
        raise HTTPException(status_code=400, detail="โหมด manual ต้องระบุ preferred_ssid ที่ต้องการให้บอร์ดเกาะ")

    payload: dict[str, Any] = {
        "cmd": "set_wifi_mode",
        "wifi_mode": wifi_mode,
        "preferred_ssid": preferred_ssid,
    }
    if "wifi_profiles" in body and body["wifi_profiles"] is not None:
        payload["wifi_profiles"] = _sanitize_and_validate_wifi_profiles(body["wifi_profiles"])

    _require_node_support(node_id, "set_wifi_mode")
    res = await hub.dispatch_command(payload, target_node_ids=[node_id])
    if not res.get(node_id):
        raise HTTPException(status_code=503, detail=f"บอร์ด {node_id} ออฟไลน์ ไม่สามารถสั่งสลับ Wi-Fi ได้")

    database.log_audit(
        actor="web_operator",
        action="NODE_WIFI_MODE",
        target=node_id,
        status="SUCCESS",
        details=f"wifi_mode={wifi_mode}, preferred_ssid={preferred_ssid or '-'}, profiles={len(payload.get('wifi_profiles') or [])}",
    )
    return {
        "success": True,
        "node_id": node_id,
        "wifi_mode": wifi_mode,
        "preferred_ssid": preferred_ssid,
        "profiles_count": len(payload.get("wifi_profiles") or []),
    }


@app.post("/api/nodes/{node_id}/config")
async def push_node_config(node_id: str, body: dict[str, Any]):
    """Push runtime configuration or network IP settings to an online ESP32-C3 node over WebSocket."""
    hub = get_node_hub()
    existing_nodes = database.list_nodes()

    # Protect production board 192.168.100.254 on master_host, static_ip, and wifi_profiles
    if _clean_host_only(body.get("master_host")) == "192.168.100.254" or _clean_host_only(body.get("static_ip")) == "192.168.100.254":
        raise HTTPException(status_code=403, detail="ไม่อนุญาตให้ใช้ IP บอร์ดผลิตจริง (192.168.100.254)")
    sanitized_profiles: list[dict[str, Any]] | None = None
    if "wifi_profiles" in body and body["wifi_profiles"] is not None:
        sanitized_profiles = _sanitize_and_validate_wifi_profiles(body["wifi_profiles"])

    ip_mode = str(body.get("ip_mode") or "").strip().lower()
    if ip_mode == "static":
        static_ip = str(body.get("static_ip") or "").strip()
        req_master_host = str(body.get("master_host") or "").strip()
        if static_ip:
            if req_master_host and static_ip == req_master_host:
                raise HTTPException(
                    status_code=409,
                    detail=f"IP คงที่ {static_ip} ซ้ำกับ IP บอร์ดแม่ กรุณาเลือก IP อื่น",
                )
            dup_ip = next(
                (
                    n
                    for n in existing_nodes
                    if n["node_id"] != node_id
                    and (
                        str(n.get("ip") or "").strip() == static_ip
                        or str((hub.merge_live_node(n) or {}).get("ip") or "").strip() == static_ip
                    )
                ),
                None,
            )
            if dup_ip:
                raise HTTPException(
                    status_code=409,
                    detail=f"IP {static_ip} ซ้ำกับบอร์ด {dup_ip['node_id']} กรุณาเลือก IP อื่น",
                )

    # Support safe wireless node_id rename (new_node_id) with duplicate check & settings preservation
    raw_new_id = str(body.get("new_node_id") or "").strip()
    if raw_new_id and raw_new_id != node_id:
        if any(n["node_id"] == raw_new_id for n in existing_nodes):
            raise HTTPException(
                status_code=409,
                detail=f"รหัสโซน '{raw_new_id}' มีอยู่ในระบบแล้ว กรุณาใช้รหัสอื่น",
            )

    cmd_name = "update_network" if ip_mode in ("dhcp", "static") else "update_config"
    clean_body: dict[str, Any] = {}
    for k, v in body.items():
        if v is None or k in ("new_node_id", "cmd"):
            continue
        if isinstance(v, str) and not v.strip():
            if k == "static_ip" and ip_mode == "dhcp":
                clean_body[k] = ""
            continue
        if k == "wifi_profiles" and sanitized_profiles is not None:
            clean_body[k] = sanitized_profiles
            continue
        if k == "master_host" and isinstance(v, str):
            clean_body[k] = _clean_host_only(v)
            continue
        clean_body[k] = v
    if raw_new_id and raw_new_id != node_id:
        clean_body["node_id"] = raw_new_id
    payload = {**clean_body, "cmd": cmd_name}
    _require_node_support(node_id, cmd_name)
    res = await hub.dispatch_command(payload, target_node_ids=[node_id])
    if not res.get(node_id):
        raise HTTPException(status_code=503, detail=f"บอร์ด {node_id} ออฟไลน์ ไม่สามารถส่งค่าตั้งค่าได้")

    if raw_new_id and raw_new_id != node_id:
        database.rename_node_id(node_id, raw_new_id)
        hub.clear_node_state(node_id)
    raw_new_name = str(clean_body.get("node_name") or "").strip()
    if raw_new_name:
        database.set_node_name(raw_new_id or node_id, raw_new_name)
    database.log_audit(
        actor="web_operator",
        action="NODE_CONFIG",
        target=raw_new_id or node_id,
        status="SUCCESS",
        details=f"cmd={cmd_name}, keys={','.join(sorted(clean_body.keys()))}",
    )
    return {"success": True, "node_id": raw_new_id or node_id, "old_node_id": node_id, "cmd": cmd_name}


@app.post("/api/nodes/{node_id}/action")
async def trigger_node_action(node_id: str, body: dict[str, Any]):
    """Trigger remote self_test, reboot, or factory_reset on an online ESP32-C3 child node."""
    action = str(body.get("action") or "").strip().lower()
    if action not in ("self_test", "reboot", "factory_reset"):
        raise HTTPException(status_code=400, detail="คำสั่งไม่ถูกต้อง (รองรับ self_test, reboot, factory_reset)")
    hub = get_node_hub()
    _require_node_support(node_id, action)
    res = await hub.dispatch_command({"cmd": action}, target_node_ids=[node_id])
    if not res.get(node_id):
        raise HTTPException(status_code=503, detail=f"บอร์ด {node_id} ออฟไลน์ ไม่สามารถส่งคำสั่งได้")
    database.log_audit(
        actor="web_operator",
        action="NODE_ACTION",
        target=node_id,
        status="SUCCESS",
        details=f"action={action}",
    )
    return {"success": True, "node_id": node_id, "action": action}


@app.get("/api/system/settings")
async def get_system_settings():
    """Get persisted system and audio default settings."""
    return database.get_app_settings()


@app.post("/api/system/settings")
async def update_system_settings(req: SystemSettingsRequest):
    """Save system and audio default settings and apply live timing & GPIO pin parameters."""
    norm_pin = str(req.relay_pin or "").strip().upper()
    if norm_pin not in config.GPIO_PROFILES:
        raise HTTPException(
            status_code=400,
            detail=f"ขา GPIO {norm_pin or req.relay_pin} ไม่ถูกต้องหรือเป็นขาที่ระบบสงวนไว้",
        )

    lighting_cfg_mod = _get_lighting_gpio_config()
    if lighting_cfg_mod is not None and lighting_cfg_mod.CONFIG_PATH.exists():
        lighting_cfg = lighting_cfg_mod.load_config()
        open_pin = str(lighting_cfg.get("open_btn_pin", "")).strip().upper()
        close_pin = str(lighting_cfg.get("close_btn_pin", "")).strip().upper()
        if norm_pin in (open_pin, close_pin):
            raise HTTPException(
                status_code=400,
                detail=f"ขา {norm_pin} ซ้ำกับขาปุ่มกดของระบบไฟ (open_btn_pin={open_pin}, close_btn_pin={close_pin})",
            )

    payload = req.model_dump()
    payload["relay_pin"] = norm_pin
    saved = database.save_app_settings(payload)

    if lighting_cfg_mod is not None:
        try:
            current_cfg = lighting_cfg_mod.load_config()
            current_cfg["output_pin"] = saved["relay_pin"]
            current_cfg["relay_pin_updated_at"] = saved["relay_pin_updated_at"]
            lighting_cfg_mod.save_config(current_cfg)
        except Exception as e:
            logger.warning(f"Failed to sync relay_pin to lighting config.json: {e}")

    gpio_relay.get_relay().set_pin_profile(saved.get("relay_pin", config.GPIO_PIN_NAME))
    audio_driver.get_audio_driver().set_master_volume(saved.get("master_volume", 100))
    engine = scheduler_engine.get_scheduler_engine()
    engine.prewarm_seconds = float(saved["prewarm_seconds"])
    engine.cooldown_seconds = float(saved["cooldown_seconds"])
    return saved

@app.post("/api/system/factory-reset")
async def trigger_factory_reset(req: FactoryResetRequest):
    """Factory reset: stops audio, halts prewarm, wipes schedules/presets/logs, resets IDs to 1."""
    if req.confirm is not True:
        raise HTTPException(status_code=400, detail="กรุณายืนยันการล้างข้อมูลทั้งระบบ (confirm: true)")

    engine = scheduler_engine.get_scheduler_engine()
    await engine.emergency_stop()
    try:
        await get_node_hub().dispatch_emergency_stop(int(getattr(engine, "emergency_epoch", 0)))
    except Exception as exc:
        logger.warning(f"[FACTORY RESET] Child node emergency stop dispatch failed: {exc}")

    database.factory_reset_database()

    p_dir = config.BASE_DIR / "audio_presets"
    if p_dir.exists():
        for f in p_dir.iterdir():
            if f.is_file():
                try:
                    f.unlink()
                except OSError:
                    pass
    p_dir.mkdir(parents=True, exist_ok=True)

    cache_dirs: list[Path] = []
    for cand in (config.AUDIO_CACHE_DIR, config.BASE_DIR / "audio_cache"):
        resolved = cand.resolve()
        if resolved not in cache_dirs:
            cache_dirs.append(resolved)
    for c_dir in cache_dirs:
        if c_dir.exists():
            for f in c_dir.iterdir():
                if f.is_file() and f.name not in ("chime_intro.wav", "chime_outro.wav"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
        c_dir.mkdir(parents=True, exist_ok=True)

    logger.info("[FACTORY RESET] System operational data wiped, sequences reset to 1.")
    return {"success": True, "message": "ล้างข้อมูลทั้งระบบเรียบร้อยแล้ว รายการใหม่จะเริ่มต้นที่ ID 1"}

@app.websocket("/ws/status")
async def websocket_status_feed(websocket: WebSocket):
    """High-frequency real-time telemetry WebSocket feed (1Hz)."""
    cfg = config.load_runtime_config()
    if security.is_auth_required(websocket, cfg):
        session_token = websocket.cookies.get(security.SESSION_COOKIE_NAME)
        session = security.verify_session_cookie(session_token, security.get_session_secret(cfg))
        api_key = websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")
        api_key_ok = security.verify_api_key(api_key, cfg["pa_api_key"])
        if not session and not api_key_ok:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    _active_websockets.add(websocket)

    engine = scheduler_engine.get_scheduler_engine()
    status = engine.get_realtime_status()
    status["network"] = {
        "eth0": config.OPI_LAN_IP,
        "wlan0": config.OPI_WIFI_IP,
    }
    status["rtc"] = rtc_time.get_rtc_info()
    status["nodes_summary"] = _get_nodes_summary()

    try:
        await websocket.send_json(status)
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        _active_websockets.discard(websocket)


@app.websocket("/ws/node/{node_id}")
async def websocket_node_channel(websocket: WebSocket, node_id: str):
    cfg = config.load_runtime_config()
    if not security.verify_node_token(websocket.headers.get("x-node-token"), cfg["node_token"]):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    hub = get_node_hub()
    await hub.connect(node_id, websocket)
    client_ip = websocket.client.host if (websocket.client and websocket.client.host) else ""
    try:
        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive_json(), timeout=90.0)
            except asyncio.TimeoutError:
                logger.warning(f"[WS NODE] Idle timeout (90s) for node {node_id}; closing stale connection")
                break
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            event = str(msg.get("event") or "").strip().lower()
            try:
                if event == "register":
                    hub.handle_register(node_id, msg, client_ip=client_ip)
                    await asyncio.wait_for(
                        websocket.send_json({"cmd": "time_sync", "server_time_epoch": time.time()}),
                        timeout=2.0,
                    )
                elif event == "heartbeat":
                    hub.handle_heartbeat(node_id, msg, client_ip=client_ip)
                    await asyncio.wait_for(
                        websocket.send_json({"cmd": "heartbeat_ack", "server_time_epoch": time.time()}),
                        timeout=2.0,
                    )
                elif event in ("ack", "playback_done", "stopped", "error"):
                    hub.handle_node_event(node_id, event, msg)
                    database.log_audit(
                        actor=f"node:{node_id}",
                        action=f"NODE_{event.upper()}",
                        target=node_id,
                        status="ERROR" if event == "error" or msg.get("ok") is False else "SUCCESS",
                        details=json.dumps(msg, ensure_ascii=False),
                    )
            except (WebSocketDisconnect, asyncio.CancelledError):
                raise
            except Exception as frame_exc:
                logger.warning(f"[WS NODE] Ignoring malformed message from {node_id}: {frame_exc}")
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        hub.disconnect(node_id, websocket)
