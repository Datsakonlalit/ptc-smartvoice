"""Orange Pi PC Plus Auto-PA Database & Schedule Window Guard.

Features:
- SQLite configured with WAL (Write-Ahead Logging) and NORMAL synchronous mode.
- Schedule, Audit Log, and System State persistent tables.
- 5-Layer Safeguard #2: Schedule Window Guard for overlap prevention and 65s notice.
"""

from datetime import datetime, timedelta
import json
import os
import shutil
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from app.core import config

DEFAULT_SCHEDULE_PROFILE: str = "ตารางเรียนปกติ"
DEFAULT_SCHEDULE_PROFILES: tuple[str, ...] = ("ตารางเรียนปกติ", "ตารางสอบ", "วันกีฬาสี")


def serialize_target_nodes(target_nodes: list[str] | str | None) -> str:
    """Normalize target_nodes list/string into a compact JSON array string (or '' for all zones)."""
    cleaned = parse_target_nodes(target_nodes)
    if not cleaned:
        return ""
    return json.dumps(cleaned, ensure_ascii=False)


def parse_target_nodes(raw: Any) -> list[str]:
    """Parse stored target_nodes (JSON array string, CSV string, or list) into deduplicated node IDs."""
    items: list[Any] = []
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, str) and parsed.strip():
                items = [parsed]
            else:
                items = []
        except Exception:
            items = [part for part in s.split(",")]
    else:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        nid = str(x or "").strip()
        if nid and nid not in seen:
            seen.add(nid)
            out.append(nid)
    return out

_CACHE_LOCK = threading.RLock()
_THREAD_LOCAL_POOL = threading.local()
_ALL_POOLED_CONNS: dict[sqlite3.Connection, tuple[str, dict[str, sqlite3.Connection]]] = {}
_POOL_LOCK = threading.Lock()

_wal_initialized_paths: set[str] = set()
_nodes_table_initialized_paths: set[str] = set()
_app_settings_cache: dict[str, dict[str, Any]] = {}
_system_state_cache: dict[tuple[str, str], str | None] = {}
_presets_cache: dict[tuple[str, int], dict[str, Any] | None] = {}
_schedules_cache: dict[tuple[str, bool], list[dict[str, Any]]] = {}
_holidays_cache: dict[tuple[str, str, bool], list[dict[str, Any]]] = {}


class _PooledSQLiteConnection:
    """Thin proxy around a thread-local SQLite connection whose .close() keeps the connection warm."""

    __slots__ = ("_conn", "_path_key")

    def __init__(self, conn: sqlite3.Connection, path_key: str) -> None:
        self._conn = conn
        self._path_key = path_key

    def close(self) -> None:
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
        except Exception:
            pass

    def real_close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_conn", "_path_key"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)

    def __enter__(self) -> "_PooledSQLiteConnection":
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> Any:
        return self._conn.__exit__(exc_type, exc_val, exc_tb)


def close_pooled_connections(db_path: Path | str | None = None) -> None:
    """Close cached thread-local SQLite connections across all threads (safe before VACUUM / file replacement)."""
    target_keys: set[str] | None = None
    if db_path is not None:
        p = Path(db_path)
        target_keys = {str(p), str(p.resolve()) if p.parent.exists() else str(p)}
    to_close: list[sqlite3.Connection] = []
    with _POOL_LOCK:
        for conn, (path_key, thread_map) in list(_ALL_POOLED_CONNS.items()):
            if target_keys is None or path_key in target_keys:
                _ALL_POOLED_CONNS.pop(conn, None)
                if thread_map.get(path_key) is conn:
                    thread_map.pop(path_key, None)
                to_close.append(conn)
    pool_map: dict[str, sqlite3.Connection] | None = getattr(_THREAD_LOCAL_POOL, "conns", None)
    if pool_map:
        for k in list(pool_map.keys()):
            if target_keys is None or k in target_keys:
                c = pool_map.pop(k, None)
                if c is not None and c not in to_close:
                    to_close.append(c)
    for c in to_close:
        try:
            c.close()
        except Exception:
            pass


def _db_key(db_path: Path | str | None = None) -> str:
    return str(Path(db_path) if db_path else config.DB_PATH)


def invalidate_db_caches(
    db_path: Path | str | None = None,
    *,
    settings: bool = True,
    schedules: bool = True,
    holidays: bool = True,
    presets: bool = True,
) -> None:
    """Invalidate in-memory read caches for the given db_path immediately on write."""
    key = _db_key(db_path)
    with _CACHE_LOCK:
        if settings:
            _app_settings_cache.pop(key, None)
            for k in [k for k in _system_state_cache if k[0] == key]:
                _system_state_cache.pop(k, None)
        if schedules:
            for k in [k for k in _schedules_cache if k[0] == key]:
                _schedules_cache.pop(k, None)
        if holidays:
            for k in [k for k in _holidays_cache if k[0] == key]:
                _holidays_cache.pop(k, None)
        if presets:
            for k in [k for k in _presets_cache if k[0] == key]:
                _presets_cache.pop(k, None)


def _ensure_nodes_table_once(conn: Any, db_path: Path | str | None = None) -> None:
    key = _db_key(db_path)
    with _CACHE_LOCK:
        if key in _nodes_table_initialized_paths:
            return
    _ensure_nodes_table(conn)
    with _CACHE_LOCK:
        _nodes_table_initialized_paths.add(key)


def _should_pool_path(target_path: Path, explicit_db_path: Path | str | None) -> bool:
    if explicit_db_path is not None:
        return False
    low = str(target_path).lower()
    if "pytest-of-" in low or "\\temp\\" in low or "/tmp/" in low:
        return False
    return True


def get_db_connection(db_path: Path | str | None = None) -> Any:
    """Return a WAL-configured SQLite connection (thread-local pooled for production DB)."""
    target_path = Path(db_path) if db_path else config.DB_PATH
    path_key = str(target_path)
    can_pool = _should_pool_path(target_path, db_path)

    if can_pool:
        pool_map: dict[str, sqlite3.Connection] | None = getattr(_THREAD_LOCAL_POOL, "conns", None)
        if pool_map is None:
            pool_map = {}
            _THREAD_LOCAL_POOL.conns = pool_map
        pooled = pool_map.get(path_key)
        if pooled is not None:
            try:
                if pooled.in_transaction:
                    pooled.rollback()
                return _PooledSQLiteConnection(pooled, path_key)
            except Exception:
                pool_map.pop(path_key, None)
                with _POOL_LOCK:
                    _ALL_POOLED_CONNS.pop(pooled, None)

    with _CACHE_LOCK:
        need_wal_setup = path_key not in _wal_initialized_paths
    if need_wal_setup:
        target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target_path, timeout=10.0, check_same_thread=not can_pool)
    conn.row_factory = sqlite3.Row

    if need_wal_setup:
        conn.execute("PRAGMA journal_mode=WAL;")
        with _CACHE_LOCK:
            _wal_initialized_paths.add(path_key)
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-4000;")
    conn.execute("PRAGMA mmap_size=33554432;")
    conn.execute("PRAGMA foreign_keys=ON;")

    if can_pool:
        pool_map = getattr(_THREAD_LOCAL_POOL, "conns", None)
        if pool_map is None:
            pool_map = {}
            _THREAD_LOCAL_POOL.conns = pool_map
        pool_map[path_key] = conn
        with _POOL_LOCK:
            _ALL_POOLED_CONNS[conn] = (path_key, pool_map)
        return _PooledSQLiteConnection(conn, path_key)
    return conn

DB_BACKUPS_KEPT = 7


def _db_is_sound(path: Path) -> bool:
    """False only when the file itself is damaged, not when it is merely busy."""
    try:
        conn = sqlite3.connect(path, timeout=10.0)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return True
    except sqlite3.DatabaseError:
        return False


def backup_db(db_path: Path | str | None = None) -> Path | None:
    """Keep one checked copy per day next to the database, for a power cut that damages it."""
    path = Path(db_path) if db_path else Path(config.DB_PATH)
    if not path.is_file():
        return None
    folder = path.parent / "db_backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.stem}-{datetime.now():%Y%m%d}.db"
    part = target.with_suffix(".part")
    part.unlink(missing_ok=True)
    source, copy = sqlite3.connect(path, timeout=10.0), sqlite3.connect(part)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    if not _db_is_sound(part):
        part.unlink(missing_ok=True)
        return None
    os.replace(part, target)
    for old in sorted(folder.glob(f"{path.stem}-*.db"))[:-DB_BACKUPS_KEPT]:
        old.unlink(missing_ok=True)
    return target


def restore_db_if_damaged(db_path: Path | str | None = None) -> str | None:
    """Put a damaged database aside and use the newest sound copy. Returns that copy's name, "" for a new empty one."""
    path = Path(db_path) if db_path else Path(config.DB_PATH)
    if not path.is_file() or path.stat().st_size == 0 or _db_is_sound(path):
        return None
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    for suffix in ("", "-wal", "-shm"):
        part = Path(f"{path}{suffix}")
        if part.exists():
            part.rename(f"{path}.damaged-{stamp}{suffix}")
    for copy in sorted((path.parent / "db_backups").glob(f"{path.stem}-*.db"), reverse=True):
        if _db_is_sound(copy):
            shutil.copy2(copy, path)
            return copy.name
    return ""


def init_db(db_path: Path | str | None = None) -> None:
    """Initialize database tables, indexes, and initial state."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()

    cursor.executescript(
        """
        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            speaker_gender TEXT DEFAULT 'female',
            speed REAL DEFAULT 1.20,
            chime_rounds INTEGER DEFAULT 1,
            use_outro INTEGER DEFAULT 1,
            queue_order INTEGER DEFAULT 1,
            scheduled_time TEXT NOT NULL,
            repeat_pattern TEXT DEFAULT 'daily',
            specific_date TEXT,
            audio_path TEXT,
            audio_duration REAL DEFAULT 0.0,
            audio_hash TEXT,
            is_ready INTEGER DEFAULT 0,
            is_enabled INTEGER DEFAULT 1,
            auto_disable_weekly INTEGER DEFAULT 0,
            last_played_at TEXT,
            expires_at TEXT,
            profile_name TEXT DEFAULT 'ตารางเรียนปกติ',
            target_nodes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT,
            status TEXT NOT NULL,
            details TEXT
        );

        CREATE TABLE IF NOT EXISTS system_state (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS presets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            voice TEXT DEFAULT 'female',
            speed REAL DEFAULT 1.20,
            use_chime INTEGER DEFAULT 1,
            repeats INTEGER DEFAULT 1,
            use_outro INTEGER DEFAULT 1,
            is_enabled INTEGER DEFAULT 1,
            retention_label TEXT,
            expires_at TEXT,
            audio_status TEXT DEFAULT 'pending',
            audio_error TEXT,
            audio_revision INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS holidays (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            holiday_type TEXT NOT NULL,
            enabled INTEGER DEFAULT 1,
            is_recurring INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS broadcast_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            title TEXT,
            message TEXT,
            audio_duration REAL DEFAULT 0.0,
            status TEXT NOT NULL,
            details TEXT
        );

        CREATE TABLE IF NOT EXISTS nodes (
            node_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            gpio_pin TEXT DEFAULT 'PA20',
            ip TEXT DEFAULT '',
            enabled INTEGER DEFAULT 1,
            relay_state INTEGER DEFAULT 0,
            state TEXT DEFAULT 'OFFLINE',
            cpu_temp REAL,
            disk_free_mb INTEGER,
            app_version TEXT DEFAULT '',
            fw_version TEXT DEFAULT '',
            last_seen TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_schedules_time ON schedules (scheduled_time);
        CREATE INDEX IF NOT EXISTS idx_schedules_enabled ON schedules (is_enabled);
        CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs (timestamp);
        CREATE INDEX IF NOT EXISTS idx_broadcast_timestamp ON broadcast_logs (timestamp);
        CREATE INDEX IF NOT EXISTS idx_holidays_dates ON holidays (start_date, end_date);
        CREATE INDEX IF NOT EXISTS idx_holidays_enabled ON holidays (enabled);
        """
    )

    try:
        cursor.execute("ALTER TABLE holidays ADD COLUMN is_recurring INTEGER DEFAULT 0;")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN use_outro INTEGER DEFAULT 1;")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN queue_order INTEGER DEFAULT 1;")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_schedules_queue ON schedules (scheduled_time, queue_order);")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN last_played_at TEXT;")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN use_outro INTEGER DEFAULT 1;")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN audio_path TEXT;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN is_audio_file INTEGER DEFAULT 0;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN duration REAL DEFAULT 0.0;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN preset_id INTEGER;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN is_enabled INTEGER DEFAULT 1;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN retention_label TEXT;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE presets ADD COLUMN expires_at TEXT;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    for col_def in (
        "audio_status TEXT DEFAULT 'pending'",
        "audio_error TEXT",
        "audio_revision INTEGER DEFAULT 1",
    ):
        try:
            cursor.execute(f"ALTER TABLE presets ADD COLUMN {col_def};")
            conn.commit()
        except sqlite3.OperationalError:
            pass

    try:
        cursor.execute("UPDATE presets SET audio_status = 'ready' WHERE is_audio_file = 1 AND (audio_status IS NULL OR audio_status = 'pending');")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN auto_disable_weekly INTEGER DEFAULT 1;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN auto_disable_days INTEGER DEFAULT 7;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN expires_at TEXT;")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN profile_name TEXT DEFAULT 'ตารางเรียนปกติ';")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN target_nodes TEXT DEFAULT '';")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # The college voice was removed: its items use the female voice, and their sound is made again
    cursor.execute(
        "UPDATE presets SET voice = 'female', audio_status = 'pending', audio_error = NULL,"
        " audio_revision = COALESCE(audio_revision, 1) + 1 WHERE voice = 'college' AND COALESCE(is_audio_file, 0) = 0;"
    )
    cursor.execute(
        "UPDATE schedules SET speaker_gender = 'female', audio_path = NULL, audio_hash = NULL, is_ready = 0"
        " WHERE speaker_gender = 'college';"
    )
    cursor.execute("UPDATE system_state SET value = 'female' WHERE key = 'default_voice' AND value = 'college';")
    conn.commit()

    cursor.execute("SELECT COUNT(*) AS cnt FROM presets")
    row = cursor.fetchone()
    if row and row["cnt"] == 0:
        now_iso = datetime.now().isoformat()
        initial_presets = [
            (
                "เคารพธงชาติเช้า",
                "ขณะนี้เวลา 08:00 น. ขอเชิญทุกท่านร่วมยืนตรงเคารพธงชาติและร้องเพลงชาติไทยโดยพร้อมเพรียงกันครับ",
                "female",
                1.00,
                1,
                1,
                1,
                now_iso,
            ),
            (
                "พักกลางวัน",
                "ขณะนี้เวลา 12:00 น. ได้เวลาพักรับประทานอาหารกลางวัน ขอให้ทุกท่านรับประทานอาหารอย่างมีความสุขครับ",
                "female",
                1.00,
                1,
                1,
                1,
                now_iso,
            ),
            (
                "เลิกเรียน/กลับบ้าน",
                "ขณะนี้เวลา 16:30 น. สิ้นสุดเวลาทำการ ขอให้ทุกท่านเดินทางกลับบ้านโดยสวัสดิภาพครับ",
                "female",
                1.00,
                1,
                1,
                1,
                now_iso,
            ),
        ]
        cursor.executemany(
            """
            INSERT INTO presets (title, text, voice, speed, use_chime, repeats, use_outro, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            initial_presets,
        )

    _ensure_nodes_table(conn)
    _nodes_table_initialized_paths.add(_db_key(db_path))
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path)

try:
    from zoneinfo import ZoneInfo
    BANGKOK_TZ = ZoneInfo("Asia/Bangkok")
except Exception:
    from datetime import timezone
    BANGKOK_TZ = timezone(timedelta(hours=7))

def normalize_local_naive(dt_input: datetime | str) -> datetime:
    """Normalize datetime object or ISO string to Asia/Bangkok naive datetime.

    If dt_input is offset-aware (e.g. +07:00, Z), it is converted to Asia/Bangkok (UTC+7)
    and stripped of tzinfo so it safely matches local time without 7-hour offsets even
    if the host OS is configured in UTC.
    """
    if isinstance(dt_input, datetime):
        dt = dt_input
    elif isinstance(dt_input, str):
        s = dt_input.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise ValueError(f"Unsupported datetime input type: {type(dt_input)}")

    if dt.tzinfo is not None:
        dt = dt.astimezone(BANGKOK_TZ).replace(tzinfo=None)
    return dt

_parse_datetime = normalize_local_naive


def safe_parse_schedule_dt(dt_input: Any) -> datetime | None:
    """Safely parse a schedule timestamp; returns None instead of crashing on corrupt DB rows."""
    if not dt_input:
        return None
    try:
        return normalize_local_naive(dt_input)
    except Exception:
        return None

class ScheduleConflictError(ValueError):
    """Raised when a schedule reservation window collides with an existing schedule."""

    def __init__(
        self,
        message: str,
        conflict_title: str,
        conflict_time: str,
        suggested_time: str,
    ) -> None:
        super().__init__(message)
        self.conflict_title = conflict_title
        self.conflict_time = conflict_time
        self.suggested_time = suggested_time

def check_schedule_window_guard(
    scheduled_time: datetime | str,
    audio_duration: float,
    exclude_id: int | None = None,
    repeat_pattern: str | None = None,
    specific_date: str | None = None,
    profile_name: str | None = None,
    db_path: Path | str | None = None,
) -> bool:
    """Schedule Window Guard (5-Layer Safeguard #2).

    Calculates the speaker reservation window:
      [scheduled_time - PREWARM_SECONDS] to [scheduled_time + audio_duration + COOLDOWN_SECONDS]

    Rejects:
      1. Schedules with past-time or less than 65s notice without repeating occurrence.
      2. Schedules whose reservation window collides with any existing enabled schedule in the same profile.
    """
    target_dt = _parse_datetime(scheduled_time)
    duration = float(audio_duration)
    now = datetime.now()
    min_notice = timedelta(seconds=config.MIN_SCHEDULE_NOTICE_SECONDS)

    if (repeat_pattern is None or profile_name is None) and exclude_id is not None:
        curr_sched = get_schedule(exclude_id, db_path=db_path)
        if curr_sched:
            if repeat_pattern is None:
                repeat_pattern = curr_sched.get("repeat_pattern", "daily")
            if profile_name is None:
                profile_name = curr_sched.get("profile_name", DEFAULT_SCHEDULE_PROFILE)

    eff_profile = (str(profile_name or "").strip()) or DEFAULT_SCHEDULE_PROFILE

    if repeat_pattern in ("daily", "weekdays", "weekends", "custom_days"):
        today_occurrence = now.replace(
            hour=target_dt.hour,
            minute=target_dt.minute,
            second=target_dt.second,
            microsecond=0,
        )
        candidate = today_occurrence if today_occurrence >= now + min_notice else (today_occurrence + timedelta(days=1))
        if repeat_pattern == "weekdays":
            while candidate.weekday() >= 5:
                candidate += timedelta(days=1)
        elif repeat_pattern == "weekends":
            while candidate.weekday() < 5:
                candidate += timedelta(days=1)
        elif repeat_pattern == "custom_days":
            allowed_days = {int(d.strip()) for d in str(specific_date or "").split(",") if d.strip().isdigit()}
            if allowed_days:
                for _ in range(7):
                    if candidate.weekday() in allowed_days:
                        break
                    candidate += timedelta(days=1)
        target_dt = candidate
    else:
        if specific_date:
            try:
                sp_d = datetime.strptime(str(specific_date).strip()[:10], "%Y-%m-%d").date()
                target_dt = target_dt.replace(year=sp_d.year, month=sp_d.month, day=sp_d.day)
            except ValueError:
                pass
        if target_dt < now + min_notice:
            raise ValueError("ไม่สามารถตั้งเวลาประกาศย้อนหลังได้ กรุณาเลือกเวลาล่วงหน้าอย่างน้อย 2 นาที")

    new_reserve_start = target_dt - timedelta(seconds=config.PREWARM_SECONDS)
    new_reserve_end = target_dt + timedelta(seconds=duration + config.COOLDOWN_SECONDS)

    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        query = (
            "SELECT id, title, scheduled_time, audio_duration, repeat_pattern, specific_date, queue_order, profile_name "
            "FROM schedules WHERE is_enabled = 1"
        )
        params: list[Any] = []
        if exclude_id is not None:
            query += " AND id != ?"
            params.append(exclude_id)
        query += " ORDER BY scheduled_time ASC, queue_order ASC, id ASC"

        cursor.execute(query, params)
        rows = cursor.fetchall()
    finally:
        conn.close()

    target_date_str = str(specific_date or target_dt.strftime("%Y-%m-%d")).strip()[:10]
    existing_reservations = []
    for row in rows:
        row_profile = (str(row["profile_name"] or "").strip()) or DEFAULT_SCHEDULE_PROFILE if "profile_name" in row.keys() else DEFAULT_SCHEDULE_PROFILE
        if row_profile != eff_profile:
            continue
        ex_pat = row["repeat_pattern"] if "repeat_pattern" in row.keys() else "daily"
        if (repeat_pattern == "weekdays" and ex_pat == "weekends") or (repeat_pattern == "weekends" and ex_pat == "weekdays"):
            continue
        existing_dt = safe_parse_schedule_dt(row["scheduled_time"])
        if existing_dt is None:
            continue
        ex_spec = (str(row["specific_date"] or "").strip()[:10]) if "specific_date" in row.keys() and row["specific_date"] else existing_dt.strftime("%Y-%m-%d")
        if ex_pat == "once":
            if existing_dt < now - timedelta(minutes=5):
                continue
            if repeat_pattern == "once" and ex_spec != target_date_str:
                continue
        existing_duration = float(row["audio_duration"] or 0.0)
        existing_reservations.append({
            "id": row["id"],
            "title": row["title"],
            "dt": existing_dt,
            "duration": existing_duration,
            "repeat_pattern": ex_pat,
            "queue_order": row["queue_order"] if "queue_order" in row.keys() and row["queue_order"] is not None else 1,
        })

    for ex in existing_reservations:
        ex_aligned_dt = target_dt.replace(
            hour=ex["dt"].hour,
            minute=ex["dt"].minute,
            second=ex["dt"].second,
            microsecond=0,
        )
        ex_aligned_start = ex_aligned_dt - timedelta(seconds=config.PREWARM_SECONDS)
        ex_aligned_end = ex_aligned_dt + timedelta(seconds=ex["duration"] + config.COOLDOWN_SECONDS)

        if max(new_reserve_start, ex_aligned_start) < min(new_reserve_end, ex_aligned_end):
            earliest_safe = ex_aligned_end + timedelta(seconds=config.PREWARM_SECONDS)
            if earliest_safe.second > 0 or earliest_safe.microsecond > 0:
                earliest_safe += timedelta(minutes=1)
            suggested_dt = earliest_safe.replace(second=0, microsecond=0)

            collision_found = True
            steps = 0
            while collision_found and steps < 1440:
                collision_found = False
                steps += 1
                sug_start = suggested_dt - timedelta(seconds=config.PREWARM_SECONDS)
                sug_end = suggested_dt + timedelta(seconds=duration + config.COOLDOWN_SECONDS)
                for other in existing_reservations:
                    other_aligned = suggested_dt.replace(
                        hour=other["dt"].hour,
                        minute=other["dt"].minute,
                        second=other["dt"].second,
                        microsecond=0,
                    )
                    other_start = other_aligned - timedelta(seconds=config.PREWARM_SECONDS)
                    other_end = other_aligned + timedelta(seconds=other["duration"] + config.COOLDOWN_SECONDS)
                    if max(sug_start, other_start) < min(sug_end, other_end):
                        suggested_dt += timedelta(minutes=1)
                        collision_found = True
                        break

            conflict_time_str = ex["dt"].strftime("%H:%M")
            suggested_time_str = suggested_dt.strftime("%H:%M")
            err_msg = (
                f"เวลาทับซ้อนกับรายการประกาศ '{ex['title']}' (เวลา {conflict_time_str} น.) "
                f"แนะนำให้ปรับเป็นเวลา {suggested_time_str} น."
            )
            raise ScheduleConflictError(
                message=err_msg,
                conflict_title=ex["title"],
                conflict_time=conflict_time_str,
                suggested_time=suggested_time_str,
            )

    return True

def create_schedule(
    title: str,
    message: str,
    scheduled_time: datetime | str,
    audio_duration: float = 0.0,
    speaker_gender: str = "female",
    speed: float = 1.20,
    chime_rounds: int = 1,
    repeat_pattern: str = "daily",
    specific_date: str | None = None,
    audio_path: str | None = None,
    audio_hash: str | None = None,
    is_ready: int = 0,
    is_enabled: int = 1,
    skip_guard: bool = False,
    use_outro: int = 1,
    queue_order: int = 1,
    preset_id: int | None = None,
    auto_disable_weekly: int = 0,
    auto_disable_days: int | None = None,
    last_played_at: str | None = None,
    expires_at: str | None = None,
    profile_name: str | None = None,
    target_nodes: list[str] | str | None = None,
    db_path: Path | str | None = None,
) -> int:
    """Create a new schedule with automatic window guard validation."""
    target_dt = _parse_datetime(scheduled_time)

    if not skip_guard:
        check_schedule_window_guard(
            scheduled_time=target_dt,
            audio_duration=audio_duration,
            repeat_pattern=repeat_pattern,
            specific_date=specific_date,
            profile_name=profile_name,
            db_path=db_path,
        )

    resolved_days = int(auto_disable_days) if auto_disable_days is not None else (7 if int(auto_disable_weekly) == 1 else 0)
    resolved_weekly = 1 if resolved_days == 7 else 0
    resolved_profile = (str(profile_name).strip() if profile_name is not None else "") or DEFAULT_SCHEDULE_PROFILE
    resolved_targets = serialize_target_nodes(target_nodes)

    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO schedules (
            title, message, speaker_gender, speed, chime_rounds,
            scheduled_time, repeat_pattern, specific_date,
            audio_path, audio_duration, audio_hash, is_ready, is_enabled,
            use_outro, queue_order, preset_id, auto_disable_weekly, auto_disable_days,
            last_played_at, expires_at, profile_name, target_nodes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            message,
            speaker_gender,
            speed,
            chime_rounds,
            target_dt.isoformat(),
            repeat_pattern,
            specific_date,
            audio_path,
            audio_duration,
            audio_hash,
            is_ready,
            is_enabled,
            int(use_outro),
            int(queue_order),
            preset_id,
            resolved_weekly,
            resolved_days,
            last_played_at,
            expires_at,
            resolved_profile,
            resolved_targets,
            now_iso,
            now_iso,
        ),
    )
    schedule_id = cursor.lastrowid
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=False, schedules=True, holidays=False)
    return int(schedule_id)

def get_schedule(schedule_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Retrieve a single schedule by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def update_schedule(
    schedule_id: int,
    db_path: Path | str | None = None,
    skip_guard: bool = False,
    **kwargs: Any,
) -> bool:
    """Update fields of an existing schedule with window guard re-validation."""
    current = get_schedule(schedule_id, db_path)
    if not current:
        return False

    new_time = kwargs.get("scheduled_time", current["scheduled_time"])
    if "scheduled_time" in kwargs:
        new_time = normalize_local_naive(kwargs["scheduled_time"])
        kwargs["scheduled_time"] = new_time.isoformat()
    new_duration = kwargs.get("audio_duration", current["audio_duration"])
    is_enabled = kwargs.get("is_enabled", current["is_enabled"])

    repeat_pattern = kwargs.get("repeat_pattern", current.get("repeat_pattern", "daily"))
    specific_date = kwargs.get("specific_date", current.get("specific_date"))

    if is_enabled and not skip_guard:
        check_schedule_window_guard(
            scheduled_time=new_time,
            audio_duration=float(new_duration),
            exclude_id=schedule_id,
            repeat_pattern=repeat_pattern,
            specific_date=specific_date,
            profile_name=kwargs.get("profile_name", current.get("profile_name")),
            db_path=db_path,
        )

    if isinstance(kwargs.get("scheduled_time"), datetime):
        kwargs["scheduled_time"] = kwargs["scheduled_time"].isoformat()

    if "queue_order" in kwargs:
        kwargs["queue_order"] = int(kwargs["queue_order"])

    if "profile_name" in kwargs:
        kwargs["profile_name"] = (str(kwargs["profile_name"]).strip() if kwargs["profile_name"] is not None else "") or DEFAULT_SCHEDULE_PROFILE

    if "target_nodes" in kwargs:
        kwargs["target_nodes"] = serialize_target_nodes(kwargs["target_nodes"])

    allowed_fields = {
        "title",
        "message",
        "speaker_gender",
        "speed",
        "chime_rounds",
        "use_outro",
        "queue_order",
        "scheduled_time",
        "repeat_pattern",
        "specific_date",
        "audio_path",
        "audio_duration",
        "audio_hash",
        "is_ready",
        "is_enabled",
        "preset_id",
        "auto_disable_weekly",
        "auto_disable_days",
        "last_played_at",
        "expires_at",
        "profile_name",
        "target_nodes",
        "updated_at",
    }
    invalid_fields = [k for k in kwargs if k not in allowed_fields]
    if invalid_fields:
        raise ValueError(f"Unsupported schedule column(s): {', '.join(invalid_fields)}")

    kwargs["updated_at"] = datetime.now().isoformat()

    fields = ", ".join(f"{k} = ?" for k in kwargs)
    values = list(kwargs.values()) + [schedule_id]

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(f"UPDATE schedules SET {fields} WHERE id = ?", values)
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=False, schedules=True, holidays=False)
    return True

def delete_schedule(schedule_id: int, db_path: Path | str | None = None) -> bool:
    """Delete a schedule by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if deleted:
        invalidate_db_caches(db_path, settings=False, schedules=True, holidays=False)
    return deleted

def list_schedules(
    db_path: Path | str | None = None, enabled_only: bool = False
) -> list[dict[str, Any]]:
    """List schedules ordered by scheduled_time ASC, queue_order ASC, id ASC."""
    cache_key = (_db_key(db_path), bool(enabled_only))
    with _CACHE_LOCK:
        cached = _schedules_cache.get(cache_key)
    if cached is not None:
        return [dict(r) for r in cached]
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    if enabled_only:
        cursor.execute(
            "SELECT * FROM schedules WHERE is_enabled = 1 ORDER BY scheduled_time ASC, queue_order ASC, id ASC"
        )
    else:
        cursor.execute(
            "SELECT * FROM schedules ORDER BY scheduled_time ASC, queue_order ASC, id ASC"
        )
    rows = cursor.fetchall()
    conn.close()
    result = [dict(r) for r in rows]
    with _CACHE_LOCK:
        _schedules_cache[cache_key] = [dict(r) for r in result]
    return result

def get_all_schedules(
    db_path: Path | str | None = None, enabled_only: bool = False
) -> list[dict[str, Any]]:
    """Retrieve all schedules ordered by scheduled_time ASC, queue_order ASC, id ASC."""
    return list_schedules(db_path=db_path, enabled_only=enabled_only)

def get_schedules_by_date(
    target_date: str | datetime,
    db_path: Path | str | None = None,
    enabled_only: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve schedules applicable for a specific date ordered by scheduled_time ASC, queue_order ASC, id ASC."""
    if isinstance(target_date, str):
        target_dt = datetime.fromisoformat(target_date.split("T")[0])
    elif isinstance(target_date, datetime):
        target_dt = target_date
    else:
        raise ValueError(f"Invalid target_date type: {type(target_date)}")

    date_str = target_dt.strftime("%Y-%m-%d")
    weekday_num = target_dt.weekday()  # 0=Monday ... 6=Sunday
    is_weekend = weekday_num >= 5

    schedules = list_schedules(db_path=db_path, enabled_only=enabled_only)
    matched = []
    for s in schedules:
        rep = s.get("repeat_pattern", "daily")
        spec = s.get("specific_date")
        s_time = s.get("scheduled_time", "")
        s_date = s_time.split("T")[0] if "T" in s_time else ""

        match = False
        if rep == "daily":
            match = True
        elif rep == "weekdays" and not is_weekend:
            match = True
        elif rep == "weekends" and is_weekend:
            match = True
        elif rep == "custom_days":
            allowed_days = {int(d.strip()) for d in str(spec or "").split(",") if d.strip().isdigit()}
            if weekday_num in allowed_days:
                match = True
        elif rep == "once":
            if spec == date_str or s_date == date_str:
                match = True
        elif spec == date_str or s_date == date_str:
            match = True

        if match:
            matched.append(s)

    def _sched_time_sort_key(x: dict[str, Any]) -> tuple[str, int, int]:
        dt_obj = safe_parse_schedule_dt(x.get("scheduled_time"))
        t_key = dt_obj.strftime("%H:%M:%S") if dt_obj is not None else str(x.get("scheduled_time") or "")
        return (
            t_key,
            x.get("queue_order") if x.get("queue_order") is not None else 1,
            x.get("id", 0),
        )

    matched.sort(key=_sched_time_sort_key)
    return matched

def get_today_schedules(
    db_path: Path | str | None = None,
    enabled_only: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve schedules applicable for today ordered by scheduled_time ASC, queue_order ASC, id ASC."""
    return get_schedules_by_date(datetime.now(), db_path=db_path, enabled_only=enabled_only)

def _parse_app_settings_map(state_map: dict[str, Any]) -> dict[str, Any]:
    prewarm_raw = state_map.get("prewarm_seconds", str(config.PREWARM_SECONDS))
    cooldown_raw = state_map.get("cooldown_seconds", str(config.COOLDOWN_SECONDS))
    default_voice = state_map.get("default_voice") or "female"
    default_speed = state_map.get("default_speed") or "1.00x"
    default_use_chime = state_map.get("default_use_chime", "1") == "1"
    default_use_outro = state_map.get("default_use_outro", "1") == "1"
    master_vol_raw = state_map.get("master_volume", "80")
    relay_pin = (state_map.get("relay_pin") or config.GPIO_PIN_NAME).upper()
    if relay_pin not in config.GPIO_PROFILES:
        relay_pin = config.GPIO_PIN_NAME
    relay_pin_updated_raw = state_map.get("relay_pin_updated_at", "0.0")
    try:
        relay_pin_updated_at = float(relay_pin_updated_raw if relay_pin_updated_raw is not None else 0.0)
    except (TypeError, ValueError):
        relay_pin_updated_at = 0.0
    try:
        prewarm_sec = max(0, min(120, int(float(prewarm_raw if prewarm_raw is not None else config.PREWARM_SECONDS))))
    except (TypeError, ValueError):
        prewarm_sec = config.PREWARM_SECONDS
    try:
        cooldown_sec = max(0, min(120, int(float(cooldown_raw if cooldown_raw is not None else config.COOLDOWN_SECONDS))))
    except (TypeError, ValueError):
        cooldown_sec = config.COOLDOWN_SECONDS
    try:
        master_vol = max(0, min(100, int(float(master_vol_raw if master_vol_raw is not None else 80))))
    except (TypeError, ValueError):
        master_vol = 80
    return {
        "prewarm_seconds": prewarm_sec,
        "cooldown_seconds": cooldown_sec,
        "default_voice": default_voice if default_voice in ("female", "male") else "female",
        "default_speed": default_speed if default_speed in ("0.92x", "1.00x", "1.20x") else "1.00x",
        "default_use_chime": default_use_chime,
        "default_use_outro": default_use_outro,
        "master_volume": master_vol,
        "relay_pin": relay_pin,
        "relay_pin_updated_at": relay_pin_updated_at,
    }


def get_init_bundle(db_path: Path | str | None = None, recent_logs_limit: int = 10) -> dict[str, Any]:
    """Batch-retrieve system pause state, settings, profiles, presets, holidays, schedules, and logs in ONE connection."""
    conn = get_db_connection(db_path)
    cur = conn.cursor()
    try:
        state_keys = ("master_pause", "active_schedule_profile", *_APP_SETTING_KEYS)
        placeholders = ",".join("?" for _ in state_keys)
        cur.execute(f"SELECT key, value FROM system_state WHERE key IN ({placeholders})", state_keys)
        state_map = {str(r["key"]): r["value"] for r in cur.fetchall()}

        master_pause = state_map.get("master_pause") == "1"
        active_profile = str(state_map.get("active_schedule_profile") or "").strip() or DEFAULT_SCHEDULE_PROFILE
        settings_bundle = _parse_app_settings_map(state_map)

        cur.execute("SELECT * FROM presets ORDER BY id ASC")
        presets = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT * FROM holidays ORDER BY start_date ASC, id ASC")
        holidays_rows = cur.fetchall()
        holidays = []
        for r in holidays_rows:
            d = dict(r)
            d["title"] = d["name"]
            d["is_active"] = bool(d["enabled"])
            d["is_recurring"] = int(d.get("is_recurring") or 0)
            holidays.append(d)

        cur.execute("SELECT * FROM schedules ORDER BY scheduled_time ASC, queue_order ASC, id ASC")
        schedules = [dict(r) for r in cur.fetchall()]

        profiles: list[str] = list(DEFAULT_SCHEDULE_PROFILES)
        seen_profiles: set[str] = set(profiles)
        if active_profile not in seen_profiles:
            seen_profiles.add(active_profile)
            profiles.append(active_profile)
        for s in schedules:
            pname = str(s.get("profile_name") or "").strip()
            if pname and pname not in seen_profiles:
                seen_profiles.add(pname)
                profiles.append(pname)

        cur.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (recent_logs_limit,))
        recent_logs = [dict(r) for r in cur.fetchall()]

        cache_key = _db_key(db_path)
        with _CACHE_LOCK:
            _app_settings_cache[cache_key] = dict(settings_bundle)

        return {
            "master_pause": master_pause,
            "presets": presets,
            "holidays": holidays,
            "schedules": schedules,
            "recent_logs": recent_logs,
            "settings": settings_bundle,
            "active_schedule_profile": active_profile,
            "schedule_profiles": profiles,
        }
    finally:
        conn.close()

def log_audit(
    actor: str,
    action: str,
    target: str | None = None,
    status: str = "SUCCESS",
    details: str | None = None,
    db_path: Path | str | None = None,
) -> None:
    """Log an audit event to the audit_logs table."""
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO audit_logs (timestamp, actor, action, target, status, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now_iso, actor, action, target, status, details),
    )
    conn.commit()
    conn.close()

def get_audit_logs(
    limit: int = 100, days: int = 30, db_path: Path | str | None = None
) -> list[dict[str, Any]]:
    """Retrieve audit history logs within the last N days (default 30 days)."""
    cutoff_iso = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT * FROM audit_logs WHERE timestamp >= ? ORDER BY id DESC LIMIT ?",
        (cutoff_iso, limit),
    )
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def cleanup_old_logs(days: int = 30, db_path: Path | str | None = None) -> int:
    """Delete audit_logs entries older than specified days (default 30 days / 1 month).

    Returns number of deleted log entries.
    """
    cutoff_iso = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM audit_logs WHERE timestamp < ?", (cutoff_iso,))
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted

def cleanup_broadcast_logs(days: int = 180, db_path: Path | str | None = None) -> int:
    """Delete broadcast_logs and audit_logs older than specified days (default 180 days).

    Returns total number of deleted log entries.
    """
    cutoff_iso = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    total_deleted = 0

    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='broadcast_logs'")
    if cursor.fetchone():
        cursor.execute("DELETE FROM broadcast_logs WHERE timestamp < ?", (cutoff_iso,))
        total_deleted += cursor.rowcount

    cursor.execute("DELETE FROM audit_logs WHERE timestamp < ?", (cutoff_iso,))
    total_deleted += cursor.rowcount

    conn.commit()
    conn.close()
    return total_deleted

def optimize_and_vacuum_db(db_path: Path | str | None = None) -> None:
    """Run PRAGMA optimize and VACUUM on database to preserve SD card/eMMC endurance."""
    target_path = Path(db_path) if db_path else config.DB_PATH
    close_pooled_connections(target_path)
    conn = sqlite3.connect(target_path, timeout=10.0)
    conn.isolation_level = None
    try:
        conn.execute("PRAGMA optimize;")
        conn.execute("VACUUM;")
    finally:
        conn.close()

def delete_audit_log(log_id: int, db_path: Path | str | None = None) -> bool:
    """Delete an audit log entry by ID.

    Returns True if row was deleted, False if not found.
    """
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM audit_logs WHERE id = ?", (log_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def delete_audit_logs_bulk(log_ids: list[int], db_path: Path | str | None = None) -> int:
    """Delete multiple audit log entries by their IDs.

    Returns number of deleted log entries.
    """
    if not log_ids:
        return 0
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    placeholders = ",".join("?" * len(log_ids))
    cursor.execute(f"DELETE FROM audit_logs WHERE id IN ({placeholders})", log_ids)
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    return int(deleted)

def get_system_state(key: str, default: str | None = None, db_path: Path | str | None = None) -> str | None:
    """Get state value from system_state table with in-memory RAM cache."""
    cache_key = (_db_key(db_path), str(key))
    with _CACHE_LOCK:
        if cache_key in _system_state_cache:
            val = _system_state_cache[cache_key]
            return val if val is not None else default
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM system_state WHERE key = ?", (key,))
    row = cursor.fetchone()
    conn.close()
    raw_val = row["value"] if row else None
    with _CACHE_LOCK:
        _system_state_cache[cache_key] = raw_val
    return raw_val if raw_val is not None else default

def set_system_state(key: str, value: str, db_path: Path | str | None = None) -> None:
    """Set or update state value in system_state table."""
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO system_state (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now_iso),
    )
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=True, schedules=False, holidays=False, presets=False)


def get_active_schedule_profile(db_path: Path | str | None = None) -> str:
    """Return the currently active schedule profile name (defaults to ตารางเรียนปกติ)."""
    val = get_system_state("active_schedule_profile", default=DEFAULT_SCHEDULE_PROFILE, db_path=db_path)
    cleaned = (str(val).strip() if val is not None else "")
    return cleaned or DEFAULT_SCHEDULE_PROFILE


def set_active_schedule_profile(profile_name: str, db_path: Path | str | None = None) -> str:
    """Persist and return the active schedule profile name."""
    cleaned = str(profile_name or "").strip()
    if not cleaned:
        raise ValueError("กรุณาระบุชื่อโปรไฟล์ตารางเวลา (profile_name)")
    set_system_state("active_schedule_profile", cleaned, db_path=db_path)
    return cleaned


def list_schedule_profiles(db_path: Path | str | None = None) -> list[str]:
    """Return ordered list of default profiles + active profile + any custom profiles in DB."""
    profiles: list[str] = list(DEFAULT_SCHEDULE_PROFILES)
    seen: set[str] = set(profiles)
    active = get_active_schedule_profile(db_path=db_path)
    if active not in seen:
        seen.add(active)
        profiles.append(active)
    try:
        conn = get_db_connection(db_path)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT profile_name FROM schedules WHERE profile_name IS NOT NULL AND TRIM(profile_name) != '' ORDER BY profile_name ASC"
        )
        rows = cursor.fetchall()
        conn.close()
        for r in rows:
            pname = str(r["profile_name"] or "").strip()
            if pname and pname not in seen:
                seen.add(pname)
                profiles.append(pname)
    except Exception:
        pass
    return profiles

def create_preset(
    title: str,
    text: str,
    voice: str = "female",
    speed: float = 1.20,
    use_chime: int = 1,
    repeats: int = 1,
    use_outro: int = 1,
    audio_path: str | None = None,
    is_audio_file: int = 0,
    duration: float = 0.0,
    is_enabled: int = 1,
    retention_label: str | None = None,
    expires_at: str | None = None,
    audio_status: str = "pending",
    audio_error: str | None = None,
    audio_revision: int = 1,
    db_path: Path | str | None = None,
) -> int:
    """Create a new message preset."""
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO presets (
            title, text, voice, speed, use_chime, repeats, use_outro,
            audio_path, is_audio_file, duration, is_enabled, retention_label, expires_at,
            audio_status, audio_error, audio_revision, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title.strip(),
            text.strip(),
            voice,
            float(speed),
            int(use_chime),
            int(repeats),
            int(use_outro),
            audio_path,
            int(is_audio_file),
            float(duration),
            int(is_enabled),
            retention_label,
            expires_at,
            audio_status,
            audio_error,
            int(audio_revision),
            now_iso,
        ),
    )
    preset_id = cursor.lastrowid
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=False, schedules=False, holidays=False, presets=True)
    return int(preset_id)

def is_preset_in_use(preset_id: int, db_path: Path | str | None = None) -> tuple[bool, str | None]:
    """Check if a preset is referenced by any active schedule."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    preset = get_preset(preset_id, db_path)
    if not preset:
        conn.close()
        return False, None

    cursor.execute("SELECT id, title FROM schedules WHERE preset_id = ?", (preset_id,))
    row = cursor.fetchone()
    if row:
        conn.close()
        return True, f"ตาราง '{row['title']}' (ID: {row['id']})"

    if preset.get("audio_path"):
        cursor.execute("SELECT id, title FROM schedules WHERE audio_path = ?", (preset["audio_path"],))
        row = cursor.fetchone()
        if row:
            conn.close()
            return True, f"ตาราง '{row['title']}' (ID: {row['id']})"

    conn.close()
    return False, None

def get_preset(preset_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Retrieve a single message preset by ID with in-memory RAM cache."""
    cache_key = (_db_key(db_path), int(preset_id))
    with _CACHE_LOCK:
        if cache_key in _presets_cache:
            cached = _presets_cache[cache_key]
            return dict(cached) if cached is not None else None
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM presets WHERE id = ?", (preset_id,))
    row = cursor.fetchone()
    conn.close()
    res = dict(row) if row else None
    with _CACHE_LOCK:
        _presets_cache[cache_key] = dict(res) if res is not None else None
    return res

def list_presets(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Retrieve all message presets ordered by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM presets ORDER BY id ASC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def update_preset(
    preset_id: int,
    db_path: Path | str | None = None,
    **kwargs: Any,
) -> bool:
    """Update fields of an existing message preset."""
    if not kwargs:
        return False
    current = get_preset(preset_id, db_path)
    if not current:
        return False

    allowed_fields = {
        "title", "text", "voice", "speed", "use_chime", "repeats", "use_outro",
        "is_enabled", "retention_label", "expires_at",
        "duration", "audio_status", "audio_error", "audio_revision",
    }
    filtered_kwargs = {k: v for k, v in kwargs.items() if k in allowed_fields}
    if not filtered_kwargs:
        return False

    fields = ", ".join(f"{k} = ?" for k in filtered_kwargs)
    values = list(filtered_kwargs.values()) + [preset_id]

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(f"UPDATE presets SET {fields} WHERE id = ?", values)
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if updated:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=False, presets=True)
    return updated

def toggle_preset(preset_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Toggle the enabled status of a message preset (1 -> 0, 0 -> 1)."""
    current = get_preset(preset_id, db_path)
    if not current:
        return None
    new_state = 0 if current.get("is_enabled", 1) == 1 else 1
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("UPDATE presets SET is_enabled = ? WHERE id = ?", (new_state, preset_id))
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=False, schedules=False, holidays=False, presets=True)
    return get_preset(preset_id, db_path)

def cleanup_expired_presets(now_iso: str | None = None, db_path: Path | str | None = None) -> list[int]:
    """Find and delete presets that have passed their expires_at ISO timestamp (preserving files still used by schedules)."""
    ref_time = now_iso or datetime.now().isoformat()
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, audio_path FROM presets WHERE expires_at IS NOT NULL AND expires_at <= ?", (ref_time,))
        rows = cursor.fetchall()
        deleted_ids = []
        for r in rows:
            pid = r["id"]
            a_path = r["audio_path"]
            cursor.execute("SELECT 1 FROM schedules WHERE preset_id = ? LIMIT 1", (pid,))
            in_use_by_sched = cursor.fetchone() is not None
            if in_use_by_sched:
                continue
            if a_path:
                cursor.execute("SELECT 1 FROM schedules WHERE audio_path = ? LIMIT 1", (a_path,))
                path_shared = cursor.fetchone() is not None
                if not path_shared:
                    try:
                        p = Path(a_path)
                        if p.is_file():
                            p.unlink()
                    except OSError:
                        pass
            cursor.execute("DELETE FROM presets WHERE id = ?", (pid,))
            deleted_ids.append(pid)
        conn.commit()
    finally:
        conn.close()
    if deleted_ids:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=False, presets=True)
    return deleted_ids

def delete_preset(preset_id: int, db_path: Path | str | None = None) -> bool:
    """Delete a message preset by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM presets WHERE id = ?", (preset_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if deleted:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=False, presets=True)
    return deleted

def create_holiday(
    name: str | None = None,
    start_date: str = "",
    end_date: str = "",
    holiday_type: str = "custom",
    enabled: int | bool = 1,
    title: str | None = None,
    is_recurring: int | bool = 0,
    db_path: Path | str | None = None,
    **kwargs: Any,
) -> int:
    """Create a new holiday or term break entry."""
    holiday_name = (name or title or kwargs.get("name") or kwargs.get("title") or "").strip()
    s_date = start_date.strip()
    e_date = end_date.strip()
    if s_date > e_date and not kwargs.get("skip_date_swap", False):
        pass

    en_int = 1 if enabled in (True, 1, "1") else 0
    raw_rec = is_recurring if is_recurring is not None else kwargs.get("is_recurring", 0)
    rec_int = 1 if raw_rec in (True, 1, "1") else 0

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO holidays (name, start_date, end_date, holiday_type, enabled, is_recurring)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (holiday_name, s_date, e_date, holiday_type, en_int, rec_int),
    )
    holiday_id = cursor.lastrowid
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=False, schedules=False, holidays=True)
    return int(holiday_id)

def get_holiday(holiday_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Retrieve a single holiday by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM holidays WHERE id = ?", (holiday_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["title"] = d["name"]
    d["is_active"] = bool(d["enabled"])
    d["is_recurring"] = int(d.get("is_recurring") or 0)
    return d

def list_holidays(
    db_path: Path | str | None = None,
    year: int | str | None = None,
    enabled_only: bool = False,
) -> list[dict[str, Any]]:
    """List holidays optionally filtered by year or enabled status."""
    cache_key = (_db_key(db_path), str(year or ""), bool(enabled_only))
    with _CACHE_LOCK:
        cached = _holidays_cache.get(cache_key)
    if cached is not None:
        return [dict(r) for r in cached]
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    query = "SELECT * FROM holidays WHERE 1=1"
    params: list[Any] = []

    if enabled_only:
        query += " AND enabled = 1"
    if year:
        y_str = str(year)
        query += " AND (is_recurring = 1 OR start_date LIKE ? OR end_date LIKE ?)"
        params.extend([f"{y_str}%", f"{y_str}%"])

    query += " ORDER BY start_date ASC, id ASC"
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()
    results = []
    for r in rows:
        d = dict(r)
        d["title"] = d["name"]
        d["is_active"] = bool(d["enabled"])
        d["is_recurring"] = int(d.get("is_recurring") or 0)
        results.append(d)
    with _CACHE_LOCK:
        _holidays_cache[cache_key] = [dict(r) for r in results]
    return results

def update_holiday(
    holiday_id: int,
    db_path: Path | str | None = None,
    **kwargs: Any,
) -> bool:
    """Update fields of an existing holiday."""
    if not kwargs:
        return False
    current = get_holiday(holiday_id, db_path)
    if not current:
        return False

    if "title" in kwargs and "name" not in kwargs:
        kwargs["name"] = kwargs["title"]
    if "is_active" in kwargs and "enabled" not in kwargs:
        kwargs["enabled"] = 1 if kwargs["is_active"] else 0
    if "is_recurring" in kwargs:
        kwargs["is_recurring"] = 1 if kwargs["is_recurring"] in (True, 1, "1") else 0

    allowed_fields = {"name", "start_date", "end_date", "holiday_type", "enabled", "is_recurring"}
    filtered_kwargs = {k: v for k, v in kwargs.items() if k in allowed_fields}
    if not filtered_kwargs:
        return False

    fields = ", ".join(f"{k} = ?" for k in filtered_kwargs)
    values = list(filtered_kwargs.values()) + [holiday_id]

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute(f"UPDATE holidays SET {fields} WHERE id = ?", values)
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if updated:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=True)
    return updated

def toggle_holiday(holiday_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Toggle enabled status of a holiday."""
    current = get_holiday(holiday_id, db_path)
    if not current:
        return None
    new_state = 0 if current["enabled"] == 1 else 1
    update_holiday(holiday_id, db_path=db_path, enabled=new_state)
    return get_holiday(holiday_id, db_path)

def toggle_holiday_recurring(holiday_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Toggle is_recurring status of a holiday (0 <-> 1)."""
    current = get_holiday(holiday_id, db_path)
    if not current:
        return None
    new_rec = 0 if current.get("is_recurring", 0) == 1 else 1
    update_holiday(holiday_id, db_path=db_path, is_recurring=new_rec)
    return get_holiday(holiday_id, db_path)

def delete_holiday(holiday_id: int, db_path: Path | str | None = None) -> bool:
    """Delete a holiday by ID."""
    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM holidays WHERE id = ?", (holiday_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    if deleted:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=True)
    return deleted

def seed_thai_public_holidays(year: int, db_path: Path | str | None = None) -> int:
    """Seed standard Thai public holidays for the specified year if not already present.
    Fixed-date holidays are seeded with is_recurring=1 (annual), lunar holidays with is_recurring=0.
    """
    holidays_data = [
        ("วันขึ้นปีใหม่", f"{year}-01-01", f"{year}-01-01", 1),
        ("วันมาฆบูชา", f"{year}-03-03" if year == 2026 else (f"{year}-02-21" if year == 2027 else f"{year}-02-15"), f"{year}-03-03" if year == 2026 else (f"{year}-02-21" if year == 2027 else f"{year}-02-15"), 0),
        ("วันจักรี", f"{year}-04-06", f"{year}-04-06", 1),
        ("วันสงกรานต์", f"{year}-04-13", f"{year}-04-15", 1),
        ("วันแรงงานแห่งชาติ", f"{year}-05-01", f"{year}-05-01", 1),
        ("วันฉัตรมงคล", f"{year}-05-04", f"{year}-05-04", 1),
        ("วันวิสาขบูชา", f"{year}-05-31" if year == 2026 else f"{year}-05-15", f"{year}-05-31" if year == 2026 else f"{year}-05-15", 0),
        ("วันเฉลิมพระชนมพรรษาสมเด็จพระนางเจ้าฯ พระบรมราชินี", f"{year}-06-03", f"{year}-06-03", 1),
        ("วันเฉลิมพระชนมพรรษาพระบาทสมเด็จพระเจ้าอยู่หัว", f"{year}-07-28", f"{year}-07-28", 1),
        ("วันอาสาฬหบูชา", f"{year}-07-29", f"{year}-07-29", 0),
        ("วันเข้าพรรษา", f"{year}-07-30", f"{year}-07-30", 0),
        ("วันแม่แห่งชาติ", f"{year}-08-12", f"{year}-08-12", 1),
        ("วันนวมินทรมหาราช", f"{year}-10-13", f"{year}-10-13", 1),
        ("วันปิยมหาราช", f"{year}-10-23", f"{year}-10-23", 1),
        ("วันพ่อแห่งชาติ", f"{year}-12-05", f"{year}-12-05", 1),
        ("วันรัฐธรรมนูญ", f"{year}-12-10", f"{year}-12-10", 1),
        ("วันสิ้นปี", f"{year}-12-31", f"{year}-12-31", 1),
    ]

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    inserted = 0

    for name, s_date, e_date, is_rec in holidays_data:
        cursor.execute(
            "SELECT id FROM holidays WHERE name = ? AND start_date = ?",
            (name, s_date),
        )
        if not cursor.fetchone():
            cursor.execute(
                """
                INSERT INTO holidays (name, start_date, end_date, holiday_type, enabled, is_recurring)
                VALUES (?, ?, ?, 'public', 1, ?)
                """,
                (name, s_date, e_date, is_rec),
            )
            inserted += 1

    conn.commit()
    conn.close()
    if inserted > 0:
        invalidate_db_caches(db_path, settings=False, schedules=False, holidays=True)
    return inserted

def check_date_suspension(date_str: str, db_path: Path | str | None = None) -> dict[str, Any]:
    """Check if scheduled announcements on date_str are suspended due to master pause or holidays.
    Supports both specific-year holidays (is_recurring=0) and annual recurring holidays (is_recurring=1).

    Returns:
        dict: {"suspended": bool, "reason": str}
    """
    val = get_system_state("master_pause", default="0", db_path=db_path)
    if val == "1":
        return {"suspended": True, "reason": "เปิดโหมดพักการประกาศชั่วคราว"}

    clean_date = date_str.split("T")[0].strip()
    cur_mm_dd = clean_date[5:]  # e.g. "04-13"

    rows = list_holidays(enabled_only=True, db_path=db_path)

    for r in rows:
        h_name = r["name"]
        h_type = r["holiday_type"]
        s_date = str(r["start_date"]).strip()
        e_date = str(r["end_date"]).strip()
        is_rec = int(r.get("is_recurring") or 0)

        is_match = False
        if is_rec == 1:
            s_mm_dd = s_date[-5:]
            e_mm_dd = e_date[-5:]
            if s_mm_dd <= e_mm_dd:
                if s_mm_dd <= cur_mm_dd <= e_mm_dd:
                    is_match = True
            else:
                if cur_mm_dd >= s_mm_dd or cur_mm_dd <= e_mm_dd:
                    is_match = True
        else:
            if s_date <= clean_date <= e_date:
                is_match = True

        if is_match:
            label = "ช่วงปิดเทอม" if h_type == "term_break" else "วันหยุด/ปิดทำการ"
            return {"suspended": True, "reason": f"{label}: {h_name}"}

    return {"suspended": False, "reason": ""}

_APP_SETTING_KEYS = (
    "prewarm_seconds",
    "cooldown_seconds",
    "default_voice",
    "default_speed",
    "default_use_chime",
    "default_use_outro",
    "master_volume",
    "relay_pin",
    "relay_pin_updated_at",
)


def get_app_settings(db_path: Path | str | None = None) -> dict[str, Any]:
    """Retrieve persisted system and audio default settings via a single batch query with RAM cache."""
    key = _db_key(db_path)
    cached = _app_settings_cache.get(key)
    if cached is not None:
        return dict(cached)

    conn = get_db_connection(db_path)
    cursor = conn.cursor()
    placeholders = ",".join("?" for _ in _APP_SETTING_KEYS)
    cursor.execute(f"SELECT key, value FROM system_state WHERE key IN ({placeholders})", _APP_SETTING_KEYS)
    state_map = {str(r["key"]): r["value"] for r in cursor.fetchall()}
    conn.close()

    prewarm_raw = state_map.get("prewarm_seconds", str(config.PREWARM_SECONDS))
    cooldown_raw = state_map.get("cooldown_seconds", str(config.COOLDOWN_SECONDS))
    default_voice = state_map.get("default_voice") or "female"
    default_speed = state_map.get("default_speed") or "1.00x"
    default_use_chime = state_map.get("default_use_chime", "1") == "1"
    default_use_outro = state_map.get("default_use_outro", "1") == "1"
    master_vol_raw = state_map.get("master_volume", "80")
    relay_pin = (state_map.get("relay_pin") or config.GPIO_PIN_NAME).upper()
    if relay_pin not in config.GPIO_PROFILES:
        relay_pin = config.GPIO_PIN_NAME
    relay_pin_updated_raw = state_map.get("relay_pin_updated_at", "0.0")
    try:
        relay_pin_updated_at = float(relay_pin_updated_raw if relay_pin_updated_raw is not None else 0.0)
    except (TypeError, ValueError):
        relay_pin_updated_at = 0.0
    try:
        prewarm_sec = max(0, min(120, int(float(prewarm_raw if prewarm_raw is not None else config.PREWARM_SECONDS))))
    except (TypeError, ValueError):
        prewarm_sec = config.PREWARM_SECONDS
    try:
        cooldown_sec = max(0, min(120, int(float(cooldown_raw if cooldown_raw is not None else config.COOLDOWN_SECONDS))))
    except (TypeError, ValueError):
        cooldown_sec = config.COOLDOWN_SECONDS
    try:
        master_vol = max(0, min(100, int(float(master_vol_raw if master_vol_raw is not None else 80))))
    except (TypeError, ValueError):
        master_vol = 80
    result = {
        "prewarm_seconds": prewarm_sec,
        "cooldown_seconds": cooldown_sec,
        "default_voice": default_voice if default_voice in ("female", "male") else "female",
        "default_speed": default_speed if default_speed in ("0.92x", "1.00x", "1.20x") else "1.00x",
        "default_use_chime": default_use_chime,
        "default_use_outro": default_use_outro,
        "master_volume": master_vol,
        "relay_pin": relay_pin,
        "relay_pin_updated_at": relay_pin_updated_at,
    }
    _app_settings_cache[key] = dict(result)
    return result


def save_app_settings(settings_data: dict[str, Any], db_path: Path | str | None = None) -> dict[str, Any]:
    """Persist system and audio default settings into system_state."""
    current = get_app_settings(db_path=db_path)
    prewarm_sec = max(0, min(120, int(settings_data.get("prewarm_seconds", current["prewarm_seconds"]))))
    cooldown_sec = max(0, min(120, int(settings_data.get("cooldown_seconds", current["cooldown_seconds"]))))
    default_voice = str(settings_data.get("default_voice", current["default_voice"]))
    if default_voice not in ("female", "male"):
        default_voice = "female"
    default_speed = str(settings_data.get("default_speed", current["default_speed"]))
    if default_speed not in ("0.92x", "1.00x", "1.20x"):
        default_speed = "1.00x"
    default_use_chime = bool(settings_data.get("default_use_chime", current["default_use_chime"]))
    default_use_outro = bool(settings_data.get("default_use_outro", current["default_use_outro"]))
    master_vol = max(0, min(100, int(settings_data.get("master_volume", current["master_volume"]))))
    relay_pin = str(settings_data.get("relay_pin", current["relay_pin"]) or config.GPIO_PIN_NAME).strip().upper()
    if relay_pin not in config.GPIO_PROFILES:
        relay_pin = config.GPIO_PIN_NAME

    provided_ts = settings_data.get("relay_pin_updated_at")
    if (
        provided_ts is not None
        and not isinstance(provided_ts, bool)
        and isinstance(provided_ts, (int, float))
        and float(provided_ts) > 0
    ):
        relay_pin_updated_at = float(provided_ts)
    elif relay_pin != current["relay_pin"] or float(current.get("relay_pin_updated_at", 0.0) or 0.0) <= 0.0:
        relay_pin_updated_at = time.time()
    else:
        relay_pin_updated_at = float(current.get("relay_pin_updated_at", 0.0) or 0.0)

    now_iso = datetime.now().isoformat()
    kv_pairs = [
        ("prewarm_seconds", str(prewarm_sec), now_iso),
        ("cooldown_seconds", str(cooldown_sec), now_iso),
        ("default_voice", default_voice, now_iso),
        ("default_speed", default_speed, now_iso),
        ("default_use_chime", "1" if default_use_chime else "0", now_iso),
        ("default_use_outro", "1" if default_use_outro else "0", now_iso),
        ("master_volume", str(master_vol), now_iso),
        ("relay_pin", relay_pin, now_iso),
        ("relay_pin_updated_at", str(relay_pin_updated_at), now_iso),
    ]
    conn = get_db_connection(db_path)
    conn.executemany(
        """
        INSERT INTO system_state (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        kv_pairs,
    )
    conn.commit()
    conn.close()
    invalidate_db_caches(db_path, settings=True, schedules=False, holidays=False, presets=False)

    log_audit(
        actor="system_operator",
        action="บันทึกการตั้งค่าระบบ (UPDATE_SYSTEM_SETTINGS)",
        target="system_state",
        status="SUCCESS",
        details=f"รีเลย์ {relay_pin}, อุ่นแอมป์ {prewarm_sec} วินาที, หน่วงปิด {cooldown_sec} วินาที, เสียงเริ่มต้น {default_voice} ({default_speed}), ความดัง {master_vol}%",
        db_path=db_path,
    )
    return get_app_settings(db_path=db_path)


def get_master_pause(db_path: Path | str | None = None) -> bool:
    """Get current master pause status."""
    return get_system_state("master_pause", default="0", db_path=db_path) == "1"

def set_master_pause(paused: bool, db_path: Path | str | None = None) -> bool:
    """Set master pause status and log event to audit_logs in Thai."""
    val_str = "1" if paused else "0"
    set_system_state("master_pause", val_str, db_path=db_path)
    log_audit(
        actor="system_operator",
        action="สลับโหมดพักการประกาศ (TOGGLE_MASTER_PAUSE)",
        target="master_pause",
        status="SUCCESS",
        details=f"{'เปิด' if paused else 'ปิด'}โหมดพักการประกาศชั่วคราว",
        db_path=db_path,
    )
    return paused

def factory_reset_database(db_path: Path | str | None = None) -> dict[str, Any]:
    """Purge all operational data, reset SQLite auto-increment sequence, and VACUUM database.

    Ensures that newly created records will start at ID = 1.
    """
    close_pooled_connections(db_path)
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM schedules;")
        cursor.execute("DELETE FROM presets;")
        cursor.execute("DELETE FROM holidays;")
        cursor.execute("DELETE FROM broadcast_logs;")
        cursor.execute("DELETE FROM audit_logs;")

        cursor.execute(
            """
            DELETE FROM sqlite_sequence
            WHERE name IN ('schedules', 'presets', 'holidays', 'broadcast_logs', 'audit_logs');
            """
        )

        cursor.execute("UPDATE system_state SET value = '0' WHERE key = 'is_master_paused' OR key = 'master_pause';")
        conn.commit()

        prev_iso = conn.isolation_level
        try:
            conn.isolation_level = None
            conn.execute("VACUUM;")
        finally:
            conn.isolation_level = prev_iso
    finally:
        conn.close()
    invalidate_db_caches(db_path)
    return {"success": True, "message": "ล้างข้อมูลฐานข้อมูลและรีเซ็ต ID เริ่มต้นที่ 1 เรียบร้อยแล้ว"}


def _ensure_nodes_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            node_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            gpio_pin TEXT DEFAULT 'PA20',
            ip TEXT DEFAULT '',
            enabled INTEGER DEFAULT 1,
            relay_state INTEGER DEFAULT 0,
            state TEXT DEFAULT 'OFFLINE',
            cpu_temp REAL,
            disk_free_mb INTEGER,
            volume INTEGER DEFAULT 80,
            app_version TEXT DEFAULT '',
            fw_version TEXT DEFAULT '',
            last_seen TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(nodes)").fetchall()}
    if "volume" not in cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN volume INTEGER DEFAULT 80")
    if "custom_name" not in cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN custom_name INTEGER DEFAULT 0")
    if "mac" not in cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN mac TEXT DEFAULT ''")
    if "fw_version" not in cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN fw_version TEXT DEFAULT ''")


def upsert_node(
    node_id: str,
    name: str,
    gpio_pin: str = "PA20",
    ip: str = "",
    app_version: str = "",
    mac: str = "",
    fw_version: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    now_iso = datetime.now().isoformat()
    clean_mac = str(mac or "").strip().upper()
    clean_fw = str(fw_version or "").strip()
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO nodes (node_id, name, gpio_pin, ip, app_version, fw_version, mac, state, last_seen, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'ONLINE', ?, ?, ?)
        ON CONFLICT(node_id) DO UPDATE SET
            name = CASE WHEN nodes.custom_name = 1 THEN nodes.name ELSE excluded.name END,
            gpio_pin = excluded.gpio_pin,
            ip = CASE WHEN excluded.ip != '' THEN excluded.ip ELSE nodes.ip END,
            app_version = CASE WHEN excluded.app_version != '' THEN excluded.app_version ELSE nodes.app_version END,
            fw_version = CASE WHEN excluded.fw_version != '' THEN excluded.fw_version ELSE nodes.fw_version END,
            mac = CASE WHEN excluded.mac != '' THEN excluded.mac ELSE nodes.mac END,
            state = 'ONLINE',
            last_seen = excluded.last_seen,
            updated_at = excluded.updated_at
        """,
        (node_id, name, gpio_pin, ip, app_version, clean_fw, clean_mac, now_iso, now_iso, now_iso),
    )
    conn.commit()
    cursor.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else {}


def update_node_heartbeat(
    node_id: str,
    state: str,
    relay_state: int,
    cpu_temp: float | None,
    disk_free_mb: int | None,
    ip: str = "",
    volume: int | None = None,
    fw_version: str = "",
    db_path: Path | str | None = None,
) -> None:
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    vol_val = max(0, min(100, int(volume))) if volume is not None else None
    clean_fw = str(fw_version or "").strip()
    cursor.execute(
        """
        UPDATE nodes
        SET state = ?,
            relay_state = ?,
            cpu_temp = ?,
            disk_free_mb = ?,
            ip = CASE WHEN ? != '' THEN ? ELSE ip END,
            volume = COALESCE(?, volume),
            fw_version = CASE WHEN ? != '' THEN ? ELSE fw_version END,
            last_seen = ?,
            updated_at = ?
        WHERE node_id = ?
        """,
        (state, int(relay_state), cpu_temp, disk_free_mb, ip, ip, vol_val, clean_fw, clean_fw, now_iso, now_iso, node_id),
    )
    conn.commit()
    conn.close()


def set_node_volume(node_id: str, volume: int, db_path: Path | str | None = None) -> bool:
    now_iso = datetime.now().isoformat()
    vol = max(0, min(100, int(volume)))
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE nodes SET volume = ?, updated_at = ? WHERE node_id = ?",
        (vol, now_iso, node_id),
    )
    changed = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def list_nodes(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM nodes ORDER BY node_id ASC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_node_enabled(node_id: str, enabled: bool, db_path: Path | str | None = None) -> bool:
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE nodes SET enabled = ?, updated_at = ? WHERE node_id = ?",
        (1 if enabled else 0, now_iso, node_id),
    )
    changed = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def set_node_name(node_id: str, name: str, db_path: Path | str | None = None) -> bool:
    clean_name = str(name or "").strip()
    if not clean_name:
        return False
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE nodes SET name = ?, custom_name = 1, updated_at = ? WHERE node_id = ?",
        (clean_name, now_iso, node_id),
    )
    changed = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def rename_node_id(old_node_id: str, new_node_id: str, db_path: Path | str | None = None) -> bool:
    """Atomically migrate a child node's primary key node_id and update schedules.target_nodes references."""
    old_id = str(old_node_id or "").strip()
    new_id = str(new_node_id or "").strip()
    if not old_id or not new_id or old_id == new_id:
        return False
    now_iso = datetime.now().isoformat()
    conn = get_db_connection(db_path)
    try:
        _ensure_nodes_table_once(conn, db_path)
        cursor = conn.cursor()
        cursor.execute("UPDATE nodes SET node_id = ?, updated_at = ? WHERE node_id = ?", (new_id, now_iso, old_id))
        changed = cursor.rowcount > 0
        if changed:
            cursor.execute("SELECT id, target_nodes FROM schedules WHERE target_nodes IS NOT NULL AND target_nodes != ''")
            for row in cursor.fetchall():
                nodes_list = parse_target_nodes(row["target_nodes"])
                if old_id in nodes_list:
                    migrated = [new_id if x == old_id else x for x in nodes_list]
                    cursor.execute(
                        "UPDATE schedules SET target_nodes = ?, updated_at = ? WHERE id = ?",
                        (serialize_target_nodes(migrated), now_iso, row["id"]),
                    )
        conn.commit()
    finally:
        conn.close()
    if changed:
        invalidate_db_caches(db_path, settings=False, schedules=True, holidays=False, presets=False)
    return changed


def delete_node(node_id: str, db_path: Path | str | None = None) -> bool:
    conn = get_db_connection(db_path)
    _ensure_nodes_table_once(conn, db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM nodes WHERE node_id = ?", (node_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


