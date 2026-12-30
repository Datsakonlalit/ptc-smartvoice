"""Orange Pi PC Plus Auto-PA Scheduler Engine & State Machine HAL.

Features:
- Event-Driven Non-blocking State Machine using APScheduler (AsyncIOScheduler)
- States: STANDBY -> WARMING_UP (T-60s) -> AUDIO_LOCK (T-5s) -> BROADCASTING (T=0) -> COOLDOWN (+10s)
- Smart Relay Hold: Holds PA6=HIGH continuously if next job prewarm <= 180s (config.RELAY_HOLD_GAP_SECONDS)
- Instant PA & Priority Queue: standard (60s) vs urgent (5s) pre-warming with lock concurrency
- Boot Recovery (Safeguard Layer 3): Recovers missed pre-warm windows upon system startup
- Emergency Stop: Halts audio, drops PA6 to LOW, resets state to STANDBY, logs to audit_logs
- Realtime Telemetry: Status snapshot provider for WebSocket client feeds
"""

import asyncio
from datetime import datetime, timedelta
from enum import Enum
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import time
from typing import Any, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core import config
from app.db.database import (
    backup_db,
    list_nodes,
    parse_target_nodes,
    get_db_connection,
    get_schedule,
    update_schedule,
    list_schedules,
    get_preset,
    cleanup_expired_presets,
    log_audit,
    cleanup_old_logs,
    cleanup_broadcast_logs,
    optimize_and_vacuum_db,
    get_system_state,
    set_system_state,
    normalize_local_naive,
    safe_parse_schedule_dt,
    check_date_suspension,
    get_master_pause,
    DEFAULT_SCHEDULE_PROFILE,
    get_active_schedule_profile,
)
from app.hardware.gpio_relay import GPIORelayController, get_relay
from app.audio.audio_driver import AudioDriver, get_audio_driver
from app.audio import tts_thai

logger = logging.getLogger("OrangePiPA.Scheduler")

def configure_rotating_logging(log_file: Path | str | None = None) -> None:
    """Configure RotatingFileHandler for application logging (max 5 MB x 3 backup files)."""
    target_path = Path(log_file) if log_file else (
        (config.LOCAL_DATA_DIR if hasattr(config, "LOCAL_DATA_DIR") else config.BASE_DIR / "local_data") / "app.log"
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    for h in root_logger.handlers:
        if isinstance(h, RotatingFileHandler):
            return

    handler = RotatingFileHandler(
        target_path,
        maxBytes=5 * 1024 * 1024,  # 5 MB
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s")
    handler.setFormatter(formatter)
    root_logger.addHandler(handler)

CHAIN_TRANSITION_GAP_SEC: float = 2.0

class SystemState(str, Enum):
    """Core System States."""
    STANDBY = "STANDBY"
    WARMING_UP = "WARMING_UP"
    AUDIO_LOCK = "AUDIO_LOCK"
    BROADCASTING = "BROADCASTING"
    COOLDOWN = "COOLDOWN"
    FAULT = "FAULT"
    PAUSED = "PAUSED"

class SchedulerEngine:
    """Non-blocking Event-Driven Scheduler Engine for Orange Pi Auto-PA."""

    def __init__(
        self,
        relay: GPIORelayController | None = None,
        audio_driver: AudioDriver | None = None,
        db_path: Path | str | None = None,
        prewarm_seconds: float = config.PREWARM_SECONDS,
        dac_wake_seconds: float = config.DAC_WAKE_SECONDS,
        cooldown_seconds: float = config.COOLDOWN_SECONDS,
        relay_hold_gap: float = config.RELAY_HOLD_GAP_SECONDS,
        dispatch_only: bool | None = None,
    ) -> None:
        self.relay = relay or get_relay()
        self.audio_driver = audio_driver or get_audio_driver()
        self.db_path = db_path
        self.prewarm_seconds = prewarm_seconds
        self.dac_wake_seconds = dac_wake_seconds
        self.cooldown_seconds = cooldown_seconds
        self.relay_hold_gap = relay_hold_gap
        self._dispatch_only_override = dispatch_only
        self._broadcast_dispatch_callback: Callable[[str, dict[str, Any]], Any] | None = None

        self.current_state = SystemState.STANDBY
        self._last_persisted_state: SystemState | None = None
        self.countdown_seconds: float = 0.0
        self.total_prewarm_seconds: float = float(config.PREWARM_SECONDS)
        self.playback_progress: float = 0.0
        self.current_job: dict[str, Any] | None = None
        self.next_job: dict[str, Any] | None = None

        self.audio_lock = asyncio.Lock()
        self.scheduler = AsyncIOScheduler()
        self._state_listeners: list[Callable[[SystemState, dict[str, Any]], None]] = []
        self._active_task: asyncio.Task[Any] | None = None
        self._fired_minute_keys: set[str] = set()
        self._tick_task: asyncio.Task[Any] | None = None
        self._tick_running: bool = False

        self.broadcast_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._queue_loop: asyncio.AbstractEventLoop | None = None
        self._queue_worker_task: asyncio.Task[Any] | None = None
        self._current_broadcast_future: asyncio.Future[Any] | None = None
        self._presynth_tasks: dict[int, asyncio.Task[Any]] = {}
        self.boot_recovered_at: str | None = None
        self.emergency_epoch: int = 0
        self._clock_ok: bool = False
        self._last_tick_at: datetime | None = None
        self._alive_saved_at: float = -1e9
        self._db_saved_at: float = -1e9

        configure_rotating_logging()

    def _is_dispatch_only(self) -> bool:
        """Return True when Master operates in Dispatch-Only mode (skip local relay/ALSA)."""
        if self._dispatch_only_override is not None:
            return bool(self._dispatch_only_override)
        return bool(config.load_runtime_config().get("dispatch_only", False))

    def set_broadcast_dispatcher(self, callback: Callable[[str, dict[str, Any]], Any] | None) -> None:
        """Register an optional callback (sync or async) to dispatch audio to child nodes."""
        self._broadcast_dispatch_callback = callback

    async def _invoke_broadcast_dispatcher(self, audio_path: str, sched: dict[str, Any]) -> Any:
        if not self._broadcast_dispatch_callback or not audio_path:
            return None
        try:
            res = self._broadcast_dispatch_callback(str(audio_path), sched)
            if asyncio.iscoroutine(res):
                return await res
            return res
        except Exception as e:
            logger.error(f"[DISPATCH] Child node broadcast dispatch callback failed: {e}")
            return None

    def daily_audio_cache_cleanup(
        self,
        max_idle_days: int = 30,
        max_folder_mb: float = 500.0,
        cache_dir: Path | str | None = None,
    ) -> int:
        """Scheduled daily maintenance job: delete audio files in audio_cache/ idle > 30 days or if folder > 500 MB.
        
        Safeguards:
        1. STRICT: Never delete chime files (chime_intro.wav, chime_outro.wav, or containing 'chime').
        2. STRICT: Never delete audio files referenced by active enabled schedules (is_enabled=1).
        3. Purges files idle > max_idle_days (default 30 days).
        4. If total folder size still exceeds max_folder_mb (default 500 MB), purges oldest non-chime files.
        """
        try:
            target_dir = Path(cache_dir) if cache_dir else config.AUDIO_CACHE_DIR
            if not target_dir.exists():
                return 0

            protected_filenames: set[str] = {"_metadata.json"}
            protected_paths: set[Path] = set()
            meta_path = target_dir / "_metadata.json"
            if meta_path.is_file():
                try:
                    import json as _json
                    meta_obj = _json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(meta_obj, dict):
                        for fkey, info in meta_obj.items():
                            if isinstance(info, dict) and info.get("auto_delete", True) is False:
                                protected_filenames.add(Path(str(fkey)).name.lower())
                except Exception:
                    pass
            try:
                active_schedules = list_schedules(db_path=self.db_path, enabled_only=True)
                for s in active_schedules:
                    raw_path = s.get("audio_path")
                    if raw_path:
                        p = Path(raw_path)
                        protected_filenames.add(p.name.lower())
                        stem_low = p.stem.lower()
                        protected_filenames.add(f"{stem_low}_22050.wav")
                        try:
                            protected_paths.add(p.resolve())
                        except Exception:
                            pass
                    ah = str(s.get("audio_hash") or "").strip().lower()
                    if ah:
                        protected_filenames.add(f"{ah}.wav")
                        protected_filenames.add(f"{ah}_22050.wav")
            except Exception as e:
                logger.warning(f"[MAINTENANCE] Could not query active schedules for audio cache protection: {e}")

            now = time.time()
            cutoff_seconds = max_idle_days * 86400
            deleted_count = 0

            for file_path in target_dir.rglob("*"):
                if not file_path.is_file():
                    continue

                fname_lower = file_path.name.lower()

                if "chime" in fname_lower or "silence" in fname_lower or "zero_pcm" in fname_lower:
                    continue

                if fname_lower in protected_filenames:
                    continue
                try:
                    if file_path.resolve() in protected_paths:
                        continue
                except Exception:
                    pass

                try:
                    stat = file_path.stat()
                    last_active = max(stat.st_atime, stat.st_mtime)
                    idle_seconds = now - last_active

                    if idle_seconds > cutoff_seconds:
                        file_path.unlink(missing_ok=True)
                        deleted_count += 1
                        logger.info(
                            f"[MAINTENANCE] Purged stale audio cache file: {file_path.name} "
                            f"(idle {idle_seconds / 86400:.1f} days > {max_idle_days} days)"
                        )
                except Exception as ex:
                    logger.warning(f"[MAINTENANCE] Could not inspect/delete {file_path}: {ex}")

            max_bytes = max_folder_mb * 1024 * 1024
            surviving_files: list[tuple[float, int, Path]] = []
            total_size = 0
            for file_path in target_dir.rglob("*"):
                if not file_path.is_file():
                    continue
                try:
                    st = file_path.stat()
                    total_size += st.st_size
                    fname_lower = file_path.name.lower()
                    if "chime" not in fname_lower and "silence" not in fname_lower and "zero_pcm" not in fname_lower and fname_lower not in protected_filenames:
                        try:
                            if file_path.resolve() not in protected_paths:
                                last_active = max(st.st_atime, st.st_mtime)
                                surviving_files.append((last_active, st.st_size, file_path))
                        except Exception:
                            pass
                except Exception:
                    pass

            if total_size > max_bytes:
                surviving_files.sort(key=lambda x: x[0])
                for last_active, f_sz, f_path in surviving_files:
                    if total_size <= max_bytes:
                        break
                    try:
                        f_path.unlink(missing_ok=True)
                        total_size -= f_sz
                        deleted_count += 1
                        logger.info(
                            f"[MAINTENANCE] Purged cache file for size limit: {f_path.name} ({f_sz / 1024 / 1024:.2f} MB)"
                        )
                    except Exception as ex:
                        logger.warning(f"[MAINTENANCE] Could not delete {f_path} for size cap: {ex}")

            logger.info(
                f"[MAINTENANCE] Audio cache cleanup completed: "
                f"purged {deleted_count} files idle > {max_idle_days} days or folder > {max_folder_mb} MB."
            )
            return deleted_count
        except Exception as e:
            logger.error(f"[MAINTENANCE] Error in daily audio cache cleanup: {e}")
            return 0

    def cleanup_expired_presets(self) -> list[int]:
        """Delete message presets that have passed their expires_at timestamp."""
        return cleanup_expired_presets(db_path=self.db_path)

    def daily_housekeeping(self) -> dict[str, Any]:
        """24/7 Self-Managing Housekeeping task running daily at 02:30 AM.
        
        1. Delete broadcast_logs and audit_logs older than 180 days.
        2. Delete audio cache files unaccessed > 30 days or when folder size > 500 MB (never chime).
        3. Monthly PRAGMA optimize; and VACUUM; to preserve SD card/eMMC endurance.
        """
        logger.info("[HOUSEKEEPING] Starting 24/7 daily housekeeping at 02:30 AM...")
        results: dict[str, Any] = {
            "deleted_logs": 0,
            "deleted_cache_files": 0,
            "vacuum_run": False,
        }
        try:
            results["deleted_logs"] = cleanup_broadcast_logs(days=180, db_path=self.db_path)
            logger.info(f"[HOUSEKEEPING] Purged {results['deleted_logs']} log entries older than 180 days.")

            results["deleted_cache_files"] = self.daily_audio_cache_cleanup(
                max_idle_days=30, max_folder_mb=500.0
            )

            now = datetime.now()
            last_vacuum = get_system_state("last_monthly_vacuum", db_path=self.db_path)
            run_vacuum = False
            if not last_vacuum:
                run_vacuum = True
            else:
                try:
                    last_dt = datetime.fromisoformat(last_vacuum)
                    if (now - last_dt).days >= 30:
                        run_vacuum = True
                except Exception:
                    run_vacuum = True

            if run_vacuum:
                logger.info("[HOUSEKEEPING] Executing monthly PRAGMA optimize; and VACUUM;...")
                optimize_and_vacuum_db(db_path=self.db_path)
                set_system_state("last_monthly_vacuum", now.isoformat(), db_path=self.db_path)
                results["vacuum_run"] = True
                logger.info("[HOUSEKEEPING] Monthly PRAGMA optimize and VACUUM completed successfully.")

        except Exception as e:
            logger.error(f"[HOUSEKEEPING] Housekeeping error: {e}")
            results["error"] = str(e)

        return results

    def daily_log_cleanup(self, days: int = 30) -> int:
        """Scheduled daily maintenance job: delete audit logs older than retention period."""
        try:
            deleted = cleanup_old_logs(days=days, db_path=self.db_path)
            logger.info(f"[MAINTENANCE] Daily audit log cleanup completed: removed {deleted} entries older than {days} days.")
            self.daily_audio_cache_cleanup(max_idle_days=30, max_folder_mb=500.0)
            return deleted
        except Exception as e:
            logger.error(f"[MAINTENANCE] Error in daily audit log cleanup: {e}")
            return 0

    def _ensure_loop_bound_queue(self, loop: asyncio.AbstractEventLoop) -> None:
        """Rebind broadcast_queue & audio_lock cleanly if the asyncio event loop restarted/changed."""
        if self._queue_loop is not loop:
            self.broadcast_queue = asyncio.Queue()
            self.audio_lock = asyncio.Lock()
            self._queue_loop = loop
            if self._queue_worker_task and not self._queue_worker_task.done():
                try:
                    self._queue_worker_task.cancel()
                except Exception:
                    pass
            self._queue_worker_task = None

    def start(self) -> None:
        """Start the internal APScheduler, daily cleanup cron, and continuous tick loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None:
            self._ensure_loop_bound_queue(loop)
            sched_loop = getattr(self.scheduler, "_eventloop", None)
            if sched_loop is not None and (sched_loop is not loop or sched_loop.is_closed()):
                try:
                    if self.scheduler.running and not sched_loop.is_closed():
                        self.scheduler.shutdown(wait=False)
                except Exception:
                    pass
                self.scheduler = AsyncIOScheduler(event_loop=loop)

        if not self.scheduler.running:
            try:
                self.scheduler.start()
                logger.info("APScheduler started.")
            except RuntimeError as e:
                logger.warning(f"Could not start APScheduler immediately (no running event loop): {e}")

        try:
            self.scheduler.add_job(
                self.daily_housekeeping,
                trigger="cron",
                hour=2,
                minute=30,
                id="daily_housekeeping",
                replace_existing=True,
            )
            logger.info("Registered 24/7 daily housekeeping cron job (02:30 AM).")
        except Exception as e:
            logger.error(f"Failed to register daily housekeeping cron: {e}")

        try:
            self.scheduler.add_job(
                self.daily_log_cleanup,
                trigger="cron",
                hour=0,
                minute=5,
                id="daily_log_cleanup",
                replace_existing=True,
            )
            logger.info("Registered daily audit log cleanup cron job (00:05).")
        except Exception as e:
            logger.error(f"Failed to register daily log cleanup cron: {e}")

        self._tick_running = True
        if loop and (self._tick_task is None or self._tick_task.done()):
            self._tick_task = loop.create_task(self._tick_loop())
            logger.info("Continuous scheduler tick loop started.")

        self._ensure_queue_worker()

    async def _tick_loop(self) -> None:
        """Continuous 1-second background scheduler loop for 24/7 autonomous operation."""
        while self._tick_running:
            try:
                await self.check_schedules_tick()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in scheduler tick loop: {e}")
            await asyncio.sleep(1.0)

    async def _clock_ready(self) -> bool:
        """Hold scheduled announcements while the clock may be wrong: a wrong hour is worse than a short wait."""
        if not self._clock_ok:
            from app.hardware import rtc_time

            self._clock_ok = await asyncio.to_thread(rtc_time.clock_is_trusted)
            if self._clock_ok:
                logger.info("[CLOCK] Time confirmed, scheduled announcements are on")
        return self._clock_ok

    async def _watch_time(self, now: datetime) -> None:
        """Remember when the scheduler was last alive, and report what was due while it was not."""
        try:
            if self._last_tick_at is None:
                saved = get_system_state("scheduler_alive_at", db_path=self.db_path)
                self._last_tick_at = datetime.fromisoformat(saved) if saved else now
            if (now - self._last_tick_at).total_seconds() > 35:
                self._report_missed(self._last_tick_at, now)
            self._last_tick_at = now
            mono = time.monotonic()
            if mono - self._alive_saved_at >= 60:
                self._alive_saved_at = mono
                set_system_state("scheduler_alive_at", now.isoformat(), db_path=self.db_path)
            if mono - self._db_saved_at >= 3600:
                self._db_saved_at = mono
                await asyncio.to_thread(backup_db, self.db_path)
        except Exception as e:
            logger.warning(f"[WATCH] {e}")

    def _report_missed(self, since: datetime, now: datetime) -> None:
        until = now - timedelta(seconds=30)  # Later ones are still played by the tick itself
        since = max(since + timedelta(seconds=1), now - timedelta(days=3))
        profile = get_active_schedule_profile(db_path=self.db_path)
        day = since.date()
        while day <= until.date():
            if not check_date_suspension(day.isoformat(), db_path=self.db_path)["suspended"]:
                for sched in list_schedules(db_path=self.db_path, enabled_only=True):
                    if ((str(sched.get("profile_name") or "").strip()) or DEFAULT_SCHEDULE_PROFILE) != profile:
                        continue
                    at = safe_parse_schedule_dt(sched.get("scheduled_time"))
                    if at is None or not self._is_due_on(sched, at, day):
                        continue
                    due = datetime.combine(day, at.time().replace(microsecond=0))
                    if since <= due < until and sched.get("last_played_at") != due.strftime("%Y-%m-%d %H:%M"):
                        logger.warning(f"[MISSED] '{sched.get('title')}' was due at {due}")
                        log_audit(
                            actor="SCHEDULER",
                            action="พลาดประกาศ (SCHEDULE_MISSED)",
                            target=f"schedule_{sched['id']}",
                            status="FAILED",
                            details=f"ไม่ได้ประกาศ '{sched.get('title')}' เวลา {due:%d/%m %H:%M} น. เพราะระบบปิดอยู่หรือนาฬิกายังไม่ตรง",
                            db_path=self.db_path,
                        )
            day += timedelta(days=1)

    @staticmethod
    def _is_due_on(sched: dict[str, Any], at: datetime, day: Any) -> bool:
        pattern = sched.get("repeat_pattern", "daily")
        chosen = str(sched.get("specific_date") or "").strip()
        if pattern == "once":
            return (chosen or at.date().isoformat()) == day.isoformat()
        if pattern == "custom_days":
            return str(day.weekday()) in {d.strip() for d in chosen.split(",")}
        return pattern == "daily" or (pattern == "weekdays" and day.weekday() < 5) or (pattern == "weekends" and day.weekday() >= 5)

    def _describe_delivery(self, title: str, sched: dict[str, Any], sent: Any, failed: list[str]) -> tuple[bool, str]:
        """Say which zones really got the announcement, instead of calling every attempt a success."""
        names = {n["node_id"]: n.get("name") or n["node_id"] for n in list_nodes(db_path=self.db_path) if int(n.get("enabled", 1))}
        say = lambda ids: ", ".join(names.get(i, i) for i in ids)  # noqa: E731
        reached = [nid for nid, ok in sent.items() if ok and nid not in failed]
        wanted = parse_target_nodes(sched.get("target_nodes")) or sorted(set(names) | set(sent))
        missing = [nid for nid in wanted if nid not in reached]
        if not reached:
            why = f"บอร์ดเล่นไม่สำเร็จ ({say(failed)})" if failed else f"ไม่มีบอร์ดลำโพงต่ออยู่ ({say(missing)})" if missing else "ไม่มีบอร์ดลำโพงต่ออยู่"
            return False, f"ประกาศ '{title}' ไม่ออกลำโพง: {why}"
        return True, f"ประกาศ '{title}' ออกที่ {say(reached)}" + (f" แต่ไม่ถึง {say(missing)}" if missing else "")

    async def check_schedules_tick(self, simulated_now: datetime | None = None) -> list[dict[str, Any]]:
        """Evaluate all active database schedules against current (or simulated) time.
        
        Evaluates:
        1. Repeat patterns: daily, weekdays (Mon-Fri), weekends (Sat-Sun), once
        2. Pre-warm window [target - prewarm_seconds, target) -> PA6=HIGH, WARMING_UP
        3. Broadcast window [target, target + 30s) -> plays audio
        4. Idempotency (exact-once execution per minute)
        5. Active holidays / term break suspension (skips and logs to audit_logs)
        6. Master Pause suspension (skips automatic schedules)
        """
        if simulated_now is None and not await self._clock_ready():
            return []
        now = simulated_now or datetime.now()
        if now.tzinfo is not None:
            now = normalize_local_naive(now)
        if simulated_now is None:
            await self._watch_time(now)

        today_str = now.strftime("%Y-%m-%d")
        today_date = now.date()

        if len(self._fired_minute_keys) > 200:
            self._fired_minute_keys = {k for k in self._fired_minute_keys if today_str in k}

        susp = check_date_suspension(today_str, db_path=self.db_path)
        active_profile = get_active_schedule_profile(db_path=self.db_path)

        schedules = list_schedules(db_path=self.db_path, enabled_only=True)
        triggered_jobs: list[dict[str, Any]] = []

        for sched in schedules:
            sched_profile = (str(sched.get("profile_name") or "").strip()) or DEFAULT_SCHEDULE_PROFILE
            if sched_profile != active_profile:
                continue

            if sched.get("preset_id"):
                preset = get_preset(sched["preset_id"], db_path=self.db_path)
                if preset and preset.get("is_enabled", 1) == 0:
                    logger.debug(f"Skipping schedule '{sched.get('title')}' (ID: {sched['id']}) because preset {sched['preset_id']} is disabled")
                    continue

            raw_days = sched.get("auto_disable_days")
            disable_days = int(raw_days) if raw_days is not None else (7 if sched.get("auto_disable_weekly", 0) == 1 else 0)
            if disable_days > 0:
                created_raw = sched.get("created_at")
                if created_raw:
                    try:
                        c_dt = normalize_local_naive(created_raw)
                        if (now - c_dt).total_seconds() >= disable_days * 86400:
                            update_schedule(sched["id"], is_enabled=0, skip_guard=True, db_path=self.db_path)
                            log_audit(
                                actor="SCHEDULER",
                                action="ปิดการใช้งานอัตโนมัติ (AUTO_DISABLE_WEEKLY)",
                                target=f"schedule_{sched['id']}",
                                status="SUCCESS",
                                details=f"ตารางเวลา '{sched.get('title')}' ครบกำหนด {disable_days} วันแล้ว ระบบปรับเป็น Disable อัตโนมัติ",
                                db_path=self.db_path,
                            )
                            logger.info(f"Schedule {sched['id']} '{sched.get('title')}' auto-disabled after {disable_days} days")
                            continue
                    except Exception as e:
                        logger.warning(f"Error checking auto_disable_days for schedule {sched['id']}: {e}")

            pat = sched.get("repeat_pattern", "daily")
            target_dt = safe_parse_schedule_dt(sched.get("scheduled_time"))
            if target_dt is None:
                logger.warning(f"[SCHEDULER] Skipping schedule ID {sched.get('id')} with invalid scheduled_time: {sched.get('scheduled_time')!r}")
                continue

            matches_today = False
            if pat == "daily":
                matches_today = True
            elif pat == "weekdays":
                matches_today = (now.weekday() < 5)  # 0=Mon .. 4=Fri
            elif pat == "weekends":
                matches_today = (now.weekday() >= 5) # 5=Sat, 6=Sun
            elif pat == "once":
                sp_date = sched.get("specific_date")
                if sp_date:
                    matches_today = (sp_date == today_str)
                else:
                    matches_today = (target_dt.date() == today_date)
            elif pat == "custom_days":
                raw_days = str(sched.get("specific_date") or "").strip()
                allowed_days = {d.strip() for d in raw_days.split(",") if d.strip()}
                matches_today = str(now.weekday()) in allowed_days

            if not matches_today:
                continue

            job_target_time = now.replace(
                hour=target_dt.hour,
                minute=target_dt.minute,
                second=target_dt.second,
                microsecond=0,
            )
            prewarm_time = job_target_time - timedelta(seconds=self.prewarm_seconds)

            sched_id = sched["id"]
            prewarm_key = f"prewarm_{sched_id}_{today_str}_{job_target_time.strftime('%H:%M')}"
            broadcast_key = f"broadcast_{sched_id}_{today_str}_{job_target_time.strftime('%H:%M')}"
            current_minute_str = f"{today_str} {job_target_time.strftime('%H:%M')}"

            if susp["suspended"]:
                if prewarm_key not in self._fired_minute_keys:
                    if prewarm_time <= now <= job_target_time + timedelta(seconds=30):
                        self._fired_minute_keys.add(prewarm_key)
                        self._fired_minute_keys.add(broadcast_key)
                        logger.info(f"Skipping schedule '{sched.get('title')}' due to suspension: {susp['reason']}")
                        log_audit(
                            actor="SCHEDULER",
                            action="งดประกาศตามตาราง (SCHEDULE_SUSPENDED)",
                            target=f"schedule_{sched_id}",
                            status="SKIPPED",
                            details=f"งดประกาศตามตาราง ({susp['reason']}) สำหรับรายการ '{sched.get('title')}'",
                            db_path=self.db_path,
                        )
                continue

            if prewarm_time <= now < job_target_time:
                remaining_cd = max(0.0, (job_target_time - now).total_seconds())
                is_busy_active = self.current_state in (
                    SystemState.BROADCASTING,
                    SystemState.AUDIO_LOCK,
                    SystemState.COOLDOWN,
                )
                if not is_busy_active:
                    self.countdown_seconds = remaining_cd
                    self.current_job = sched

                if prewarm_key not in self._fired_minute_keys:
                    self._fired_minute_keys.add(prewarm_key)
                    if not self._is_dispatch_only() and not self._relay_is_on_fast():
                        self.relay.turn_on()
                    if not is_busy_active:
                        self.total_prewarm_seconds = remaining_cd
                        self._set_state(SystemState.WARMING_UP, job=sched)
                    logger.info(f"[T-60s PREWARM] Relay {self.relay.pin_name} -> ON for '{sched.get('title')}', countdown={remaining_cd:.1f}s")

                    audio_path = sched.get("audio_path")
                    if not audio_path or not Path(audio_path).exists():
                        if not self._is_dispatch_only():
                            self._spawn_presynth_task(sched)

                    if not self._is_dispatch_only():
                        try:
                            cache_dir = config.AUDIO_CACHE_DIR
                            cache_dir.mkdir(parents=True, exist_ok=True)
                            zero_file_005 = cache_dir / "_zero_pcm_warm_0.05s.wav"
                            if not zero_file_005.exists():
                                from app.audio.audio_driver import generate_zero_pcm_wav
                                generate_zero_pcm_wav(zero_file_005, duration=0.05)
                        except Exception as e:
                            logger.warning(f"[T-60s PREWARM] Pre-caching zero-pcm failed: {e}")
                    else:
                        # Dispatch-Only mode: send play_now to ESP32 at T_target - prewarm so ESP32 warms up
                        # once and starts audio at exact T_target (eliminates Double Pre-Warm delay!)
                        last_played = sched.get("last_played_at")
                        if broadcast_key not in self._fired_minute_keys and last_played != current_minute_str:
                            ref_now = now if simulated_now is not None else datetime.now()
                            exact_rem = max(0, int(round((job_target_time - ref_now).total_seconds())))
                            sched["_dispatch_prewarm_sec"] = exact_rem
                            sched["_dispatch_target_dt"] = job_target_time.isoformat()
                            self.enqueue_broadcast({
                                "type": "schedule",
                                "schedule": sched,
                                "audio_path": sched.get("audio_path"),
                                "duration": sched.get("audio_duration", 5.0),
                                "epoch": self.emergency_epoch,
                            })
                            self._fired_minute_keys.add(broadcast_key)
                            update_schedule(sched_id, last_played_at=current_minute_str, skip_guard=True, db_path=self.db_path)
                            sched["last_played_at"] = current_minute_str
                            if sched.get("repeat_pattern") == "once":
                                update_schedule(sched_id, is_enabled=0, skip_guard=True, db_path=self.db_path)
                                sched["is_enabled"] = 0
                            logger.info(
                                f"[EXACT-TIME DISPATCH] Sent '{sched.get('title')}' to ESP32 nodes "
                                f"with prewarm={exact_rem}s (target={job_target_time.strftime('%H:%M:%S')})"
                            )

                    triggered_jobs.append({"action": "prewarm", "schedule": sched})

            elif job_target_time <= now <= job_target_time + timedelta(seconds=30):
                last_played = sched.get("last_played_at")
                if broadcast_key not in self._fired_minute_keys and last_played != current_minute_str:
                    self._fired_minute_keys.add(broadcast_key)
                    self._fired_minute_keys.add(prewarm_key)

                    update_schedule(sched_id, last_played_at=current_minute_str, skip_guard=True, db_path=self.db_path)
                    sched["last_played_at"] = current_minute_str

                    if sched.get("repeat_pattern") == "once":
                        update_schedule(sched_id, is_enabled=0, skip_guard=True, db_path=self.db_path)
                        sched["is_enabled"] = 0
                        logger.info(f"[ONCE] Auto-disabled single-run schedule ID {sched_id} ('{sched.get('title')}') before broadcast")
                        log_audit(
                            actor="SCHEDULER_ENGINE",
                            action="ปิดใช้งานตารางแบบครั้งเดียว (AUTO_DISABLE_ONCE)",
                            target=f"schedule_{sched_id}",
                            status="DISABLED",
                            details=f"ปิดการทำงานของตารางเวลาแบบครั้งเดียวอัตโนมัติก่อนประกาศ ('{sched.get('title')}')",
                            db_path=self.db_path,
                        )

                    logger.info(f"[T=0 BROADCAST] Enqueueing execution pipeline for '{sched.get('title')}'")
                    if not self._is_dispatch_only() and not self.relay.is_on():
                        self.relay.turn_on()
                    triggered_jobs.append({"action": "broadcast", "schedule": sched})
                    self.enqueue_job(sched, skip_prewarm=True)

        return triggered_jobs

    def _spawn_presynth_task(self, sched: dict[str, Any]) -> None:
        """Spawn a non-blocking, per-schedule deduplicated background TTS pre-synthesis task."""
        sched_id = int(sched.get("id") or 0)
        existing = self._presynth_tasks.get(sched_id)
        if existing is not None and not existing.done():
            return

        async def _run_presynth() -> None:
            try:
                logger.info(f"[T-60s PREWARM] Background pre-synthesizing audio for '{sched.get('title')}'...")
                res = await asyncio.to_thread(
                    tts_thai.synthesize_announcement,
                    text=sched.get("message", "ประกาศ"),
                    voice=sched.get("speaker_gender", "female"),
                    speed=f"{sched.get('speed', 1.0)}x",
                    use_chime=int(sched.get("chime_rounds", 1)) > 0,
                    repeats=max(1, int(sched.get("chime_rounds", 1))),
                    force_fallback=False,
                    use_outro=bool(sched.get("use_outro", 1)),
                )
                sched["audio_path"] = res["audio_path"]
                sched["audio_duration"] = res["audio_duration"]
                if sched_id:
                    update_schedule(
                        sched_id,
                        audio_path=res["audio_path"],
                        audio_duration=res["audio_duration"],
                        skip_guard=True,
                        db_path=self.db_path,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[T-60s PREWARM] Background pre-synthesis failed for schedule {sched_id}: {e}")
            finally:
                if self._presynth_tasks.get(sched_id) is asyncio.current_task():
                    self._presynth_tasks.pop(sched_id, None)

        try:
            loop = asyncio.get_running_loop()
            self._presynth_tasks[sched_id] = loop.create_task(_run_presynth())
        except RuntimeError:
            pass

    def prepare_missing_audio(self) -> None:
        """Make the sound of enabled schedules that have none, or only a stand-in, before they are due."""
        for sched in list_schedules(enabled_only=True, db_path=self.db_path):
            path = sched.get("audio_path")
            if not path or not Path(path).is_file() or tts_thai.is_stand_in(path):
                self._spawn_presynth_task(sched)

    def _ensure_queue_worker(self) -> None:
        """Ensure the serial broadcast queue worker is running on the active event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._ensure_loop_bound_queue(loop)
        if self._queue_worker_task is None or self._queue_worker_task.done():
            self._queue_worker_task = loop.create_task(self._queue_worker_loop())

    def enqueue_broadcast(self, item: dict[str, Any]) -> None:
        """Enqueue an announcement into the serialized ALSA broadcast queue."""
        self._ensure_queue_worker()
        self.broadcast_queue.put_nowait(item)

    def enqueue_job(
        self,
        sched: dict[str, Any],
        skip_prewarm: bool = False,
        future: asyncio.Future[Any] | None = None,
    ) -> None:
        """Enqueue a schedule dict for sequential broadcast."""
        item = {
            "type": "schedule",
            "schedule": sched,
            "skip_prewarm": skip_prewarm,
            "future": future,
        }
        self.enqueue_broadcast(item)

    async def _queue_worker_loop(self) -> None:
        """Continuously process queued broadcast announcements strictly sequentially through ALSA."""
        while True:
            try:
                item = await self.broadcast_queue.get()
            except asyncio.CancelledError:
                break
            except RuntimeError as e:
                if "different event loop" in str(e).lower() or "closed" in str(e).lower():
                    logger.warning(f"Broadcast queue bound to stale event loop; exiting worker cleanly: {e}")
                    break
                logger.error(f"Error popping from broadcast queue: {e}")
                await asyncio.sleep(0.1)
                continue
            except Exception as e:
                logger.error(f"Error popping from broadcast queue: {e}")
                await asyncio.sleep(0.1)
                continue

            try:
                await self._process_queued_broadcast(item)
            except asyncio.CancelledError:
                fut = item.get("future")
                if fut and not fut.done():
                    fut.set_result(False)
                break
            except Exception as e:
                logger.error(f"Error processing broadcast item: {e}", exc_info=True)
            finally:
                self.broadcast_queue.task_done()

    async def _process_queued_broadcast(self, item: dict[str, Any]) -> None:
        """Execute playback pipeline for a single queued broadcast item."""
        sched = item.get("schedule", {})
        skip_prewarm = item.get("skip_prewarm", False)
        item_mode = item.get("mode", "standard")
        item_type = item.get("type", "schedule")
        future = item.get("future")

        self._current_broadcast_future = future
        enqueued_epoch = item.get("epoch")
        if enqueued_epoch is not None and int(enqueued_epoch) != self.emergency_epoch:
            if future and not future.done():
                future.set_result(False)
            return
        job_epoch = self.emergency_epoch
        try:
            self.current_job = sched
            job_title = sched.get("title", f"Job #{sched.get('id', 'unknown')}")
            audio_path = sched.get("audio_path")
            duration = float(sched.get("audio_duration") or 5.0)

            logger.info(
                f"--- [SERIAL QUEUE] Starting playback for: '{job_title}' "
                f"(pending in queue: {self.broadcast_queue.qsize()}) ---"
            )

            if item_type == "schedule":
                today_str = datetime.now().strftime("%Y-%m-%d")
                pat = str(sched.get("repeat_pattern") or "daily").strip().lower()
                if pat == "once":
                    target_date_str = str(sched.get("specific_date") or sched.get("scheduled_time") or today_str).split("T")[0]
                    check_date = target_date_str if target_date_str else today_str
                    susp = check_date_suspension(check_date, db_path=self.db_path)
                    if not susp["suspended"] and check_date != today_str:
                        susp = check_date_suspension(today_str, db_path=self.db_path)
                else:
                    susp = check_date_suspension(today_str, db_path=self.db_path)

                if susp["suspended"]:
                    reason = susp["reason"]
                    logger.info(f"Skipping schedule '{job_title}' due to suspension: {reason}")
                    log_audit(
                        actor="SCHEDULER",
                        action="งดประกาศตามตาราง (SCHEDULE_SUSPENDED)",
                        target=f"schedule_{sched.get('id')}",
                        status="SKIPPED",
                        details=f"งดประกาศตามตาราง ({reason}) สำหรับรายการ '{job_title}'",
                        db_path=self.db_path,
                    )
                    self.current_job = None
                    if future and not future.done():
                        future.set_result(True)
                    self._set_state(SystemState.STANDBY)
                    return

            if self._is_dispatch_only():
                if not audio_path or not Path(audio_path).exists():
                    logger.info(f"[DISPATCH_ONLY] Audio file {audio_path} missing. Synthesizing before dispatch.")
                    sp_raw = sched.get("speed", 1.0)
                    sp_str = f"{sp_raw}x" if not str(sp_raw).endswith("x") else str(sp_raw)
                    ch_rounds = int(sched.get("chime_rounds", 1) if sched.get("chime_rounds") is not None else 1)
                    res = await asyncio.to_thread(
                        tts_thai.synthesize_announcement,
                        text=sched.get("message", "ประกาศ"),
                        voice=sched.get("speaker_gender", "female"),
                        speed=sp_str,
                        use_chime=ch_rounds > 0,
                        repeats=max(1, ch_rounds),
                        use_outro=bool(sched.get("use_outro", 1)),
                    )
                    audio_path = res["audio_path"]
                    duration = res["audio_duration"]

                if sched.get("_dispatch_target_dt"):
                    try:
                        tgt_dt = normalize_local_naive(sched["_dispatch_target_dt"])
                        sched["_dispatch_prewarm_sec"] = max(0, int(round((tgt_dt - datetime.now()).total_seconds())))
                    except Exception:
                        pass

                # Verify actual WAV duration on disk so long audio is tracked accurately
                if audio_path and Path(audio_path).is_file():
                    try:
                        import wave as _wave
                        with _wave.open(str(audio_path), "rb") as _wf:
                            _wav_dur = _wf.getnframes() / float(_wf.getframerate())
                            if _wav_dur > duration:
                                duration = _wav_dur
                    except Exception:
                        pass

                if self.emergency_epoch != job_epoch:
                    logger.warning(f"[DISPATCH_ONLY] Aborting '{job_title}' before dispatch due to Emergency Stop.")
                    if future and not future.done():
                        future.set_result(False)
                    return

                self._set_state(SystemState.BROADCASTING, job=sched)
                self.playback_progress = 1.0
                sent_at = time.monotonic()
                dispatched_result: Any = None
                if item_type == "schedule" or item.get("dispatch_to_nodes", False):
                    dispatched_result = await self._invoke_broadcast_dispatcher(str(audio_path), sched)
                # A board that is reconnecting right now still gets the announcement if it is back in time
                if isinstance(dispatched_result, dict) and not any(dispatched_result.values()) and sched.get("_dispatch_target_dt"):
                    due = normalize_local_naive(sched["_dispatch_target_dt"])
                    while datetime.now() < due + timedelta(seconds=30) and self.emergency_epoch == job_epoch:
                        await asyncio.sleep(2.0)
                        left = (due - datetime.now()).total_seconds()
                        sched["_dispatch_prewarm_sec"] = int(max(left, min(5.0, self.prewarm_seconds)))
                        dispatched_result = await self._invoke_broadcast_dispatcher(str(audio_path), sched)
                        if isinstance(dispatched_result, dict) and any(dispatched_result.values()):
                            logger.info(f"[DISPATCH_ONLY] '{job_title}' reached a board that came back")
                            break
                    if self.emergency_epoch != job_epoch:
                        if future and not future.done():
                            future.set_result(False)
                        return

                # Anti-collision & Long Audio Hold: wait while child nodes are actively playing
                dispatched_ok = (
                    isinstance(dispatched_result, dict)
                    and any(bool(v) for v in dispatched_result.values())
                )
                try:
                    from app.services.node_hub import get_node_hub
                    hub = get_node_hub()
                except Exception:
                    hub = None

                if dispatched_ok or (hub is not None and hub.has_active_broadcast()):
                    prewarm_est = float(
                        sched.get("_dispatch_prewarm_sec")
                        if sched.get("_dispatch_prewarm_sec") is not None
                        else (item.get("prewarm_seconds", self.prewarm_seconds) or 0.0)
                    )
                    expected_total = max(1.0, float(duration) + max(0.0, prewarm_est))
                    max_wait_sec = expected_total + 120.0
                    start_t = time.monotonic()
                    while True:
                        if self.emergency_epoch != job_epoch or self.current_state in (SystemState.STANDBY, SystemState.FAULT):
                            logger.warning(f"[DISPATCH_ONLY] '{job_title}' interrupted by Emergency Stop.")
                            if future and not future.done():
                                future.set_result(False)
                            return
                        elapsed = time.monotonic() - start_t
                        self.playback_progress = min(99.5, (elapsed / expected_total) * 100.0) if expected_total > 0 else 99.5
                        self._set_state(SystemState.BROADCASTING, job=sched)
                        # Finish early if all nodes reported playback_done and minimum grace elapsed
                        if hub is not None and not hub.has_active_broadcast() and elapsed >= min(2.0, duration):
                            break
                        # Safety cap if a node silently dropped without sending playback_done
                        if elapsed >= max_wait_sec:
                            logger.warning(
                                f"[DISPATCH_ONLY] Safety cap reached ({max_wait_sec:.1f}s) for '{job_title}', releasing lock."
                            )
                            if hub is not None:
                                hub.clear_active_jobs()
                            break
                        await asyncio.sleep(0.2)

                self.playback_progress = 100.0
                self._set_state(SystemState.BROADCASTING, job=sched)

                sched_id_val = sched.get("id")
                actor_name = "SCHEDULER_ENGINE" if item_type == "schedule" else "INSTANT_BROADCAST"
                failed_nodes = hub.nodes_failed_since(sent_at) if hub is not None else []
                sent = dispatched_result if isinstance(dispatched_result, dict) else item.get("dispatched_nodes")
                if isinstance(sent, dict):
                    delivered, summary = self._describe_delivery(job_title, sched, sent, failed_nodes)
                else:
                    delivered, summary = not failed_nodes, f"ประกาศ '{job_title}'" + (" บอร์ดเล่นไม่สำเร็จ" if failed_nodes else "")
                log_audit(
                    actor=actor_name,
                    action="JOB_COMPLETED" if delivered else "ประกาศไม่ออกลำโพง (JOB_FAILED)",
                    target=f"schedule_{sched_id_val}" if sched_id_val else "instant_pa",
                    status="SUCCESS" if delivered else "FAILED",
                    details=f"{summary} ({duration:.1f} วินาที)",
                    db_path=self.db_path,
                )

                if item_type == "schedule" and sched.get("repeat_pattern") == "once" and sched_id_val:
                    from app.db.database import update_schedule
                    update_schedule(sched_id_val, is_enabled=0, skip_guard=True, db_path=self.db_path)

                if not self.broadcast_queue.empty():
                    await asyncio.sleep(CHAIN_TRANSITION_GAP_SEC)

                self._set_state(SystemState.STANDBY)
                if future and not future.done():
                    future.set_result(True)
                self.current_job = None
                self.playback_progress = 0.0
                self.countdown_seconds = 0.0
                return

            need_prewarm = (not skip_prewarm) and (
                not self.relay.is_on() or (item_mode == "urgent" and self.current_state == SystemState.WARMING_UP)
            )
            if need_prewarm:
                self.countdown_seconds = self.calculate_prewarm_countdown(item)
                self.total_prewarm_seconds = self.countdown_seconds
                self._set_state(SystemState.WARMING_UP, job=sched)
                if not self.relay.is_on():
                    self.relay.turn_on()
                if self.relay.read_back() != 1:
                    logger.error(f"[FATAL] {self.relay.pin_name} read_back verify FAILED during WARMING_UP!")
                    self._set_state(SystemState.FAULT)
                    if future and not future.done():
                        future.set_result(False)
                    return

                step_sleep = 0.1
                while self.countdown_seconds > 0 and self.current_state == SystemState.WARMING_UP:
                    await asyncio.sleep(step_sleep)
                    self.countdown_seconds = max(0.0, self.countdown_seconds - step_sleep)

                if self.current_state != SystemState.WARMING_UP:
                    if future and not future.done():
                        future.set_result(False)
                    return
            else:
                if not self._relay_is_on_fast():
                    self.relay.turn_on()
                logger.info(f"[SMART RELAY HOLD] Relay {self.relay.pin_name} ON for '{job_title}', skipping pre-warm delay.")

            self._set_state(SystemState.AUDIO_LOCK, job=sched)
            async with self.audio_lock:
                if not audio_path or not Path(audio_path).exists():
                    logger.error(f"Audio file {audio_path} missing. Attempting emergency synthesis.")
                    sp_raw = sched.get("speed", 1.0)
                    sp_str = f"{sp_raw}x" if not str(sp_raw).endswith("x") else str(sp_raw)
                    ch_rounds = int(sched.get("chime_rounds", 1) if sched.get("chime_rounds") is not None else 1)
                    res = await asyncio.to_thread(
                        tts_thai.synthesize_announcement,
                        text=sched.get("message", "ประกาศ"),
                        voice=sched.get("speaker_gender", "female"),
                        speed=sp_str,
                        use_chime=ch_rounds > 0,
                        repeats=max(1, ch_rounds),
                        use_outro=bool(sched.get("use_outro", 1)),
                    )
                    audio_path = res["audio_path"]
                    duration = res["audio_duration"]

                warm_dur = 0.05 if (self.relay.is_on() or skip_prewarm) else (
                    0.2 if ("prewarm_seconds" in item or item_type == "instant") else max(0.1, self.dac_wake_seconds)
                )
                self.audio_driver.play_zero_pcm_warm(duration=warm_dur)
                await asyncio.sleep(warm_dur)

                if item_type == "schedule":
                    susp_now = check_date_suspension(datetime.now().strftime("%Y-%m-%d"), db_path=self.db_path)
                    if susp_now["suspended"]:
                        reason = susp_now["reason"]
                        logger.info(f"Aborting playback for '{job_title}' due to suspension at T=0: {reason}")
                        log_audit(
                            actor="SCHEDULER",
                            action="งดประกาศตามตาราง (SCHEDULE_SUSPENDED)",
                            target=f"schedule_{sched.get('id')}",
                            status="SKIPPED",
                            details=f"งดประกาศตามตาราง ณ เวลาออกอากาศ ({reason}) สำหรับรายการ '{job_title}'",
                            db_path=self.db_path,
                        )
                        self.relay.turn_off()
                        self.current_job = None
                        if future and not future.done():
                            future.set_result(True)
                        self._set_state(SystemState.STANDBY)
                        return

                # Verify actual WAV duration on disk so stale/short DB duration never cuts long audio early
                if audio_path and Path(audio_path).is_file():
                    try:
                        import wave as _wave
                        with _wave.open(str(audio_path), "rb") as _wf:
                            _wav_dur = _wf.getnframes() / float(_wf.getframerate())
                            if _wav_dur > duration:
                                logger.info(
                                    f"[PLAYBACK] Adjusted duration for '{job_title}' from {duration:.2f}s to actual WAV {_wav_dur:.2f}s"
                                )
                                duration = _wav_dur
                    except Exception:
                        pass

                if self.emergency_epoch != job_epoch:
                    logger.warning(f"[PLAYBACK] Aborting '{job_title}' before play_wav due to Emergency Stop.")
                    if future and not future.done():
                        future.set_result(False)
                    return

                self._set_state(SystemState.BROADCASTING, job=sched)
                self.playback_progress = 0.0

                if item_type == "schedule" and audio_path:
                    await self._invoke_broadcast_dispatcher(str(audio_path), sched)

                self.audio_driver.play_wav(audio_path)
                # Give playback thread a moment to launch subprocess before checking is_playing()
                await asyncio.sleep(0.05)
                start_t = time.monotonic()
                while time.monotonic() - start_t < duration:
                    if self.emergency_epoch != job_epoch or self.current_state in (SystemState.STANDBY, SystemState.FAULT):
                        self.audio_driver.stop_audio()
                        if future and not future.done():
                            future.set_result(False)
                        return
                    elapsed = time.monotonic() - start_t
                    self.playback_progress = min(99.5, (elapsed / duration) * 100.0) if duration > 0 else 99.5
                    self._set_state(SystemState.BROADCASTING, job=sched)
                    await asyncio.sleep(0.1)

                # NEVER cut off while audio_driver is still actively playing (supports arbitrarily long files & TTS)
                last_overtime_log = time.monotonic()
                while (
                    self.emergency_epoch == job_epoch
                    and self.current_state not in (SystemState.STANDBY, SystemState.FAULT)
                    and self._audio_is_playing()
                ):
                    self.playback_progress = 99.5
                    self._set_state(SystemState.BROADCASTING, job=sched)
                    if time.monotonic() - last_overtime_log >= 30.0:
                        logger.info(
                            f"[PLAYBACK] Still playing '{job_title}' (elapsed={time.monotonic() - start_t:.1f}s), "
                            f"holding relay ON until audio finishes..."
                        )
                        last_overtime_log = time.monotonic()
                    await asyncio.sleep(0.2)

                if self.emergency_epoch != job_epoch:
                    self.audio_driver.stop_audio()
                    if future and not future.done():
                        future.set_result(False)
                    return

                actual_elapsed = time.monotonic() - start_t
                logger.info(
                    f"[PLAYBACK] Verified completion for '{job_title}': elapsed={actual_elapsed:.2f}s, "
                    f"expected={duration:.2f}s, is_playing={self.audio_driver.is_playing()}"
                )

                self.playback_progress = 100.0
                self._set_state(SystemState.BROADCASTING, job=sched)

                sched_id_val = sched.get("id")
                actor_name = "SCHEDULER_ENGINE" if item_type == "schedule" else "INSTANT_BROADCAST"
                log_audit(
                    actor=actor_name,
                    action="JOB_COMPLETED",
                    target=f"schedule_{sched_id_val}" if sched_id_val else "instant_pa",
                    status="SUCCESS",
                    details=f"Completed playback of '{job_title}', duration {duration:.1f}s",
                    db_path=self.db_path,
                )

                if item_type == "schedule" and sched.get("repeat_pattern") == "once" and sched_id_val:
                    from app.db.database import update_schedule
                    update_schedule(sched_id_val, is_enabled=0, skip_guard=True, db_path=self.db_path)
                    logger.info(f"[ONCE] Auto-disabled single-run schedule ID {sched_id_val} ('{job_title}')")
                    log_audit(
                        actor="SCHEDULER_ENGINE",
                        action="ปิดใช้งานตารางแบบครั้งเดียว (AUTO_DISABLE_ONCE)",
                        target=f"schedule_{sched_id_val}",
                        status="DISABLED",
                        details=f"ปิดการทำงานของตารางเวลาแบบครั้งเดียวอัตโนมัติหลังประกาศเสร็จสิ้น ('{job_title}')",
                        db_path=self.db_path,
                    )

                has_next_queued = not self.broadcast_queue.empty()
                if has_next_queued:
                    logger.info(
                        f"[SMART RELAY HOLD] Queue has pending items. Maintaining PA6 = HIGH. "
                        f"Inserting CHAIN_TRANSITION_GAP_SEC = {CHAIN_TRANSITION_GAP_SEC}s silence gap."
                    )
                    log_audit(
                        actor="SMART_RELAY_HOLD",
                        action="คงสถานะเปิดไฟแอมป์ (RELAY_HOLD_ACTIVE)",
                        target="GPIO_PA6",
                        status="HOLD_ON",
                        details=f"คงสถานะเปิดไฟแอมป์ต่อเนื่องสำหรับคิวถัดไป (เว้นช่องว่าง {CHAIN_TRANSITION_GAP_SEC} วินาที)",
                        db_path=self.db_path,
                    )
                    await asyncio.sleep(CHAIN_TRANSITION_GAP_SEC)
                elif self._check_smart_relay_hold():
                    logger.info(
                        f"[SMART RELAY HOLD] Next active job starts within {max(60.0, self.relay_hold_gap)}s. "
                        f"Maintaining PA6 = HIGH continuously (Relay Hold ON)."
                    )
                    log_audit(
                        actor="SMART_RELAY_HOLD",
                        action="คงสถานะเปิดไฟแอมป์ (RELAY_HOLD_ACTIVE)",
                        target="GPIO_PA6",
                        status="HOLD_ON",
                        details=f"คงสถานะเปิดไฟแอมป์ต่อเนื่องสำหรับรอบถัดไป (ช่วงว่าง <= {max(60.0, self.relay_hold_gap)} วินาที)",
                        db_path=self.db_path,
                    )
                    self._set_state(SystemState.STANDBY)
                else:
                    self._set_state(SystemState.COOLDOWN, job=sched)
                    cooldown_total = max(0.0, float(self.cooldown_seconds))
                    cooldown_start = time.monotonic()
                    while self.current_state == SystemState.COOLDOWN:
                        if not self.broadcast_queue.empty():
                            break
                        if self._audio_is_playing():
                            # Audio is still playing: never cut off; reset post-playback cooldown timer
                            cooldown_start = time.monotonic()
                            self.countdown_seconds = cooldown_total
                            await asyncio.sleep(0.2)
                            continue
                        elapsed_cd = time.monotonic() - cooldown_start
                        remaining_cd = max(0.0, cooldown_total - elapsed_cd)
                        self.countdown_seconds = remaining_cd
                        if remaining_cd <= 0.0:
                            break
                        await asyncio.sleep(min(0.2, remaining_cd))

                    if not self.broadcast_queue.empty():
                        logger.info("[SMART RELAY HOLD] Item queued during cooldown. Maintaining PA6 = HIGH.")
                        await asyncio.sleep(CHAIN_TRANSITION_GAP_SEC)
                    elif self._check_smart_relay_hold():
                        logger.info(
                            f"[SMART RELAY HOLD] Next active job starts within {max(60.0, self.relay_hold_gap)}s. "
                            f"Maintaining PA6 = HIGH (Relay Hold ON)."
                        )
                        log_audit(
                            actor="SMART_RELAY_HOLD",
                            action="คงสถานะเปิดไฟแอมป์ (RELAY_HOLD_ACTIVE)",
                            target="GPIO_PA6",
                            status="HOLD_ON",
                            details=f"คงสถานะเปิดไฟแอมป์ต่อเนื่องระหว่างคิวประกาศ (ช่วงว่าง <= {max(60.0, self.relay_hold_gap)} วินาที)",
                            db_path=self.db_path,
                        )
                        self._set_state(SystemState.STANDBY)
                    elif self.current_state == SystemState.COOLDOWN:
                        while self._audio_is_playing() and self.current_state == SystemState.COOLDOWN:
                            await asyncio.sleep(0.2)
                        if self.current_state == SystemState.COOLDOWN and not self._audio_is_playing():
                            self.relay.turn_off()
                            self._set_state(SystemState.STANDBY)

                if future and not future.done():
                    future.set_result(True)

                self.current_job = None
                self.playback_progress = 0.0
                self.countdown_seconds = 0.0
        except asyncio.CancelledError:
            if future and not future.done():
                future.set_result(False)
            raise
        except Exception as e:
            logger.error(
                f"Unhandled error in _process_queued_broadcast for '{sched.get('title', 'unknown')}': {e}",
                exc_info=True,
            )
            try:
                self.audio_driver.stop_audio()
            except Exception:
                pass
            try:
                self.relay.turn_off()
            except Exception:
                pass
            self.current_job = None
            self.playback_progress = 0.0
            self.countdown_seconds = 0.0
            try:
                self._set_state(SystemState.STANDBY)
            except Exception:
                self.current_state = SystemState.STANDBY
            try:
                log_audit(
                    actor="SCHEDULER_ENGINE",
                    action="ข้อผิดพลาดการออกอากาศ (BROADCAST_ERROR)",
                    target=f"schedule_{sched.get('id')}" if sched.get("id") else "instant_pa",
                    status="FAILED",
                    details=f"เกิดข้อผิดพลาดขณะออกอากาศ '{sched.get('title', '')}': {e}",
                    db_path=self.db_path,
                )
            except Exception:
                pass
            if future and not future.done():
                future.set_result(False)
        finally:
            self._current_broadcast_future = None

    async def _execute_job_pipeline(self, sched: dict[str, Any], skip_prewarm: bool = False) -> None:
        """Enqueue and execute job through serialized broadcast queue (Backward compatibility)."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.enqueue_job(sched, skip_prewarm=skip_prewarm, future=fut)
        await fut

    def shutdown(self) -> None:
        """Shutdown the scheduler and clean up tasks."""
        self._tick_running = False
        if self._tick_task and not self._tick_task.done():
            self._tick_task.cancel()
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
        if self._queue_worker_task and not self._queue_worker_task.done():
            self._queue_worker_task.cancel()
        for t in list(self._presynth_tasks.values()):
            if not t.done():
                t.cancel()
        self._presynth_tasks.clear()
        if self.scheduler.running:
            try:
                sched_loop = getattr(self.scheduler, "_eventloop", None)
                if sched_loop is None or not sched_loop.is_closed():
                    self.scheduler.shutdown(wait=False)
            except Exception as e:
                logger.warning(f"APScheduler shutdown skipped on closed loop: {e}")
        self._queue_loop = None
        if not self._is_dispatch_only():
            self.relay.turn_off()
        self.current_state = SystemState.STANDBY

    def add_state_listener(self, callback: Callable[[SystemState, dict[str, Any]], None]) -> None:
        """Register a callback to receive state transition events."""
        self._state_listeners.append(callback)

    def _set_state(self, state: SystemState, **kwargs: Any) -> None:
        """Update system state and notify listeners and persistent state store (only on transition)."""
        self.current_state = state
        if state != self._last_persisted_state:
            set_system_state("system_state", state.value, db_path=self.db_path)
            self._last_persisted_state = state
        payload = self.get_realtime_status()
        payload.update(kwargs)
        for listener in self._state_listeners:
            try:
                listener(state, payload)
            except Exception as e:
                logger.error(f"Error in state listener: {e}")

    def skip_prewarm(self) -> bool:
        """Immediately ends prewarm countdown and transitions to playback."""
        if self.current_state == SystemState.WARMING_UP:
            self.countdown_seconds = 0.0
            logger.info("[INSTANT PA] Prewarm countdown skipped by user request.")
            return True
        return False

    def calculate_prewarm_countdown(self, item: dict[str, Any]) -> float:
        """Calculate the exact prewarm countdown seconds for a queued broadcast item."""
        if item.get("skip_prewarm", False):
            return 0.0

        item_mode = item.get("mode", "standard")
        item_type = item.get("type", "schedule")

        if "prewarm_seconds" in item and item["prewarm_seconds"] is not None:
            return max(0.0, float(item["prewarm_seconds"]))
        elif item_mode == "urgent":
            total_prewarm = min(5.0, self.prewarm_seconds)
            dac_wake_time = max(0.1, self.dac_wake_seconds)
            return max(0.0, total_prewarm - dac_wake_time)
        else:
            total_prewarm = self.prewarm_seconds
            dac_wake_time = max(0.1, self.dac_wake_seconds)
            return max(0.0, total_prewarm - dac_wake_time)

    def _audio_is_playing(self) -> bool:
        """Check whether audio driver is actively playing (safe against unconfigured MagicMock)."""
        return self.audio_driver.is_playing() is True

    def _relay_is_on_fast(self) -> bool:
        """Read cached relay state without subprocess overhead; safely falls back for MagicMock test doubles."""
        if isinstance(self.relay, GPIORelayController):
            return self.relay.is_on_fast()
        fn = getattr(self.relay, "is_on_fast", None)
        if callable(fn):
            res = fn()
            if isinstance(res, bool):
                return res
        return bool(self.relay.is_on())

    # (text, start) while the voice of an instant announcement is being made
    preparing: tuple[str, float] | None = None

    def preparing_status(self) -> dict[str, Any] | None:
        now = self.preparing
        return {"text": now[0], "seconds": int(time.monotonic() - now[1])} if now else None

    def get_realtime_status(self) -> dict[str, Any]:
        """Generate high-frequency JSON payload for WebSocket real-time updates (zero-subprocess fast path)."""
        cd = round(max(0.0, self.countdown_seconds), 1)
        relay_on = self._relay_is_on_fast()
        return {
            "server_time": datetime.now().isoformat(),
            "state": self.current_state.value,
            "relay_state": "ON" if relay_on else "OFF",
            "relay_physical_pin": getattr(self.relay, "physical_pin", config.GPIO_PHYSICAL_PIN),
            "gpio_pin": getattr(self.relay, "pin_name", config.GPIO_PIN_NAME),
            "countdown_seconds": cd,
            "remaining_prewarm_sec": cd,
            "total_prewarm_sec": round(getattr(self, "total_prewarm_seconds", 10.0), 1),
            "playback_progress": round(min(100.0, max(0.0, self.playback_progress)), 1),
            "current_job": self.current_job,
            "next_job": self.next_job,
            "queue_size": self.broadcast_queue.qsize(),
            "preparing": self.preparing_status(),
        }

    async def schedule_single_job(self, schedule_id: int) -> None:
        """Schedule execution of a specific schedule ID asynchronously (Deprecated - Single Source of Truth in _tick_loop)."""
        sched = get_schedule(schedule_id, db_path=self.db_path)
        if not sched or not sched["is_enabled"]:
            return

        if self._tick_running:
            logger.debug(f"[SCHEDULER] schedule_single_job({schedule_id}) delegated to active _tick_loop.")
            return

        self.enqueue_job(sched, skip_prewarm=False)

    def _check_smart_relay_hold(self) -> bool:
        """Check if subsequent active schedule begins pre-warming or broadcasting within 60s or RELAY_HOLD_GAP_SECONDS."""
        schedules = list_schedules(db_path=self.db_path, enabled_only=True)
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        susp = check_date_suspension(today_str, db_path=self.db_path)
        if susp.get("suspended") or get_master_pause(db_path=self.db_path):
            return False
        hold_window = max(60.0, self.relay_hold_gap)
        active_profile = get_active_schedule_profile(db_path=self.db_path)

        for s in schedules:
            s_profile = (str(s.get("profile_name") or "").strip()) or DEFAULT_SCHEDULE_PROFILE
            if s_profile != active_profile:
                continue
            if self.current_job and s["id"] == self.current_job.get("id"):
                continue
            pat = s.get("repeat_pattern", "daily")
            if pat == "weekdays" and now.weekday() >= 5:
                continue
            if pat == "weekends" and now.weekday() < 5:
                continue
            if pat == "once" and s.get("specific_date") != today_str:
                continue
            target_t = safe_parse_schedule_dt(s.get("scheduled_time"))
            if target_t is None:
                continue
            job_target_time = now.replace(
                hour=target_t.hour,
                minute=target_t.minute,
                second=target_t.second,
                microsecond=0,
            )
            if job_target_time < now:
                continue

            prewarm_t = job_target_time - timedelta(seconds=self.prewarm_seconds)
            gap_prewarm = (prewarm_t - now).total_seconds()
            gap_broadcast = (job_target_time - now).total_seconds()

            if (0 <= gap_broadcast <= hold_window) or (0 <= gap_prewarm <= hold_window):
                self.next_job = s
                return True
        return False

    async def trigger_instant_broadcast(
        self,
        text: str,
        voice: str = "female",
        speed: str = "1.00x",
        use_chime: bool = True,
        repeats: int = 1,
        mode: str = "standard",  # "standard" (60s) or "urgent" (5s)
        use_outro: bool = True,
        override_audio_path: str | None = None,
        prewarm_seconds: float = 10.0,
        dispatched_nodes: dict[str, bool] | None = None,
    ) -> bool:
        """Trigger an instant broadcast with priority serialized ALSA queueing."""
        logger.info(f"[INSTANT PA] Triggered instant broadcast (Mode: {mode}, Prewarm: {prewarm_seconds}s)")
        audio_path = override_audio_path
        duration = 5.0
        start_epoch = self.emergency_epoch

        if not audio_path:
            res = await asyncio.to_thread(
                tts_thai.synthesize_announcement,
                text=text,
                voice=voice,
                speed=speed,
                use_chime=use_chime,
                repeats=repeats,
                use_outro=use_outro,
            )
            audio_path = res["audio_path"]
            duration = res["audio_duration"]
        elif Path(audio_path).is_file():
            try:
                import wave as _wave
                with _wave.open(str(audio_path), "rb") as _wf:
                    duration = max(duration, _wf.getnframes() / float(_wf.getframerate()))
            except Exception:
                pass

        if self.emergency_epoch != start_epoch:
            logger.warning("[INSTANT PA] Aborted after synthesis due to Emergency Stop.")
            return False

        instant_job = {
            "id": 999999,
            "title": f"Instant PA ({mode.upper()})",
            "message": text,
            "audio_path": audio_path,
            "audio_duration": duration,
            "mode": mode,
            "prewarm_seconds": prewarm_seconds,
        }

        was_already_on = self.relay.is_on() if not self._is_dispatch_only() else False
        if mode == "urgent" and not self._is_dispatch_only() and not was_already_on:
            self.relay.turn_on()
            self._set_state(SystemState.WARMING_UP, job=instant_job)

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._ensure_queue_worker()

        skip_prewarm = was_already_on and (mode == "urgent" or not self.broadcast_queue.empty())

        item = {
            "dispatched_nodes": dispatched_nodes,
            "type": "instant",
            "schedule": instant_job,
            "mode": mode,
            "prewarm_seconds": prewarm_seconds,
            "skip_prewarm": skip_prewarm,
            "epoch": self.emergency_epoch,
            "future": fut,
        }
        self.broadcast_queue.put_nowait(item)
        return await fut

    async def recover_on_boot(self) -> int:
        """Boot Recovery (Safeguard Layer 3): Automatically inspects and recovers active pre-warm jobs."""
        logger.info("[BOOT RECOVERY] Inspecting active schedule windows on system boot...")
        now = datetime.now()
        self.boot_recovered_at = now.isoformat()
        try:
            set_system_state("boot_recovered_at", self.boot_recovered_at, db_path=self.db_path)
        except Exception as e:
            logger.warning(f"[BOOT RECOVERY] Failed to persist boot_recovered_at: {e}")

        schedules = list_schedules(db_path=self.db_path, enabled_only=True)
        active_profile = get_active_schedule_profile(db_path=self.db_path)
        recovered = 0

        today_str = now.strftime("%Y-%m-%d")
        today_date = now.date()
        for s in schedules:
            s_profile = (str(s.get("profile_name") or "").strip()) or DEFAULT_SCHEDULE_PROFILE
            if s_profile != active_profile:
                continue
            pat = str(s.get("repeat_pattern") or "daily").strip().lower()
            raw_t = safe_parse_schedule_dt(s.get("scheduled_time"))
            if raw_t is None:
                logger.warning(f"[BOOT RECOVERY] Skipping schedule ID {s.get('id')} with invalid scheduled_time: {s.get('scheduled_time')!r}")
                continue
            if pat == "daily":
                matches_today = True
            elif pat == "weekdays":
                matches_today = now.weekday() < 5
            elif pat == "weekends":
                matches_today = now.weekday() >= 5
            elif pat == "custom_days":
                allowed_days = {d.strip() for d in str(s.get("specific_date") or "").split(",") if d.strip()}
                matches_today = str(now.weekday()) in allowed_days
            elif pat == "once":
                sp_date = s.get("specific_date")
                matches_today = (sp_date == today_str) if sp_date else (raw_t.date() == today_date)
            else:
                matches_today = raw_t.date() == today_date
            if not matches_today:
                continue
            target_t = now.replace(hour=raw_t.hour, minute=raw_t.minute, second=raw_t.second, microsecond=0)
            prewarm_t = target_t - timedelta(seconds=self.prewarm_seconds)

            if prewarm_t <= now < target_t:
                susp = check_date_suspension(today_str, db_path=self.db_path)
                if susp["suspended"]:
                    logger.info(f"[BOOT RECOVERY] Skipping '{s['title']}' due to suspension: {susp['reason']}")
                    continue

                logger.warning(
                    f"[BOOT RECOVERY] Boot occurred inside prewarm window for '{s['title']}'! "
                    f"Immediately powering ON relay ({self.relay.pin_name}=HIGH)."
                )
                if not self._is_dispatch_only():
                    self.relay.turn_on()
                    self._set_state(SystemState.WARMING_UP, job=s)
                    prewarm_key = f"prewarm_{s['id']}_{today_str}_{target_t.strftime('%H:%M')}"
                    self._fired_minute_keys.add(prewarm_key)
                else:
                    # Dispatch-Only: let _tick_loop handle Exact-Time Dispatch so prewarm_sec is delivered to ESP32
                    self._set_state(SystemState.WARMING_UP, job=s)

                log_audit(
                    actor="BOOT_RECOVERY",
                    action="ชดเชยการเปิดไฟตอนเริ่มระบบ (POWER_ON_COMPENSATION)",
                    target=f"schedule_{s['id']}",
                    status="RECOVERED",
                    details=f"เปิดรีเลย์ชดเชยช่วงเวลาอุ่นเครื่องตอนเริ่มระบบสำหรับรายการ '{s['title']}'",
                    db_path=self.db_path,
                )

                if not self._tick_running:
                    remaining_sec = max(0.1, (target_t - now).total_seconds())
                    async def _delayed_play(job=s, wait_time=remaining_sec) -> None:
                        await asyncio.sleep(wait_time)
                        self.enqueue_job(job, skip_prewarm=True)
                    asyncio.create_task(_delayed_play())

                recovered += 1

        return recovered

    async def emergency_stop(self, actor: str = "operator") -> bool:
        """Emergency Stop: Immediately aborts playback, cuts PA6 to LOW, resets to STANDBY."""
        self.emergency_epoch += 1
        logger.critical(f"[EMERGENCY STOP] Triggered by {actor} (epoch={self.emergency_epoch})! Halting all operations.")

        if not self._is_dispatch_only():
            self.audio_driver.stop_audio()

        if self._current_broadcast_future and not self._current_broadcast_future.done():
            self._current_broadcast_future.set_result(False)
            self._current_broadcast_future = None

        while not self.broadcast_queue.empty():
            try:
                item = self.broadcast_queue.get_nowait()
                self.broadcast_queue.task_done()
                fut = item.get("future")
                if fut and not fut.done():
                    fut.set_result(False)
            except asyncio.QueueEmpty:
                break

        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
        if self._queue_worker_task and not self._queue_worker_task.done():
            old_worker = self._queue_worker_task
            old_worker.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(old_worker), timeout=0.2)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            self._queue_worker_task = None
        for t in list(self._presynth_tasks.values()):
            if not t.done():
                t.cancel()
        self._presynth_tasks.clear()

        if not self._is_dispatch_only():
            self.relay.turn_off()

        self.current_job = None
        self.countdown_seconds = 0.0
        self.playback_progress = 0.0
        self._set_state(SystemState.STANDBY)

        log_audit(
            actor=actor,
            action="หยุดฉุกเฉิน (EMERGENCY_STOP)",
            target="SYSTEM_ALL",
            status="HALTED",
            details="สั่งหยุดฉุกเฉิน: ตัดสัญญาณเสียง ล้างคิวรอประกาศ ปิดไฟรีเลย์ PA6 และรีเซ็ตสถานะเป็น STANDBY ทันที",
            db_path=self.db_path,
        )
        return True

_engine_instance: SchedulerEngine | None = None

def get_scheduler_engine() -> SchedulerEngine:
    """Return the global SchedulerEngine singleton."""
    global _engine_instance
    if _engine_instance is None:
        _engine_instance = SchedulerEngine()
    return _engine_instance
