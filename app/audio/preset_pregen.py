"""Collision-safe background audio pre-generation coordinator for presets."""

from __future__ import annotations

import asyncio
from functools import lru_cache
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable
from weakref import WeakKeyDictionary

from app.core import config
from app.audio import tts_thai
from app.db import database

logger = logging.getLogger("ptc-smartvoice.preset_pregen")

_loop_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()
_loop_inflight: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Future[dict[str, Any]]]] = WeakKeyDictionary()
_background_tasks: set[asyncio.Task[Any]] = set()


def _get_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _loop_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _loop_semaphores[loop] = sem
    return sem


def _get_inflight_map() -> dict[str, asyncio.Future[dict[str, Any]]]:
    loop = asyncio.get_running_loop()
    inflight = _loop_inflight.get(loop)
    if inflight is None:
        inflight = {}
        _loop_inflight[loop] = inflight
    return inflight


def _normalize_voice_name(voice: Any) -> str:
    voice_str = str(voice or "female").strip()
    if voice_str in ("th-TH-PremwadeeNeural", "th-TH-NiwatNeural"):
        return voice_str
    if voice_str.lower() in ("female", "woman", "หญิง"):
        return "th-TH-PremwadeeNeural"
    if voice_str.lower() in ("male", "man", "ชาย"):
        return "th-TH-NiwatNeural"
    return tts_thai.VOICE_MAP.get(voice_str.lower(), tts_thai.VOICE_MAP["female"])


def _normalize_speed_key(speed: Any) -> str:
    if speed is None:
        return "1.00x"
    if isinstance(speed, (int, float)):
        return f"{float(speed):.2f}x"
    s = str(speed).strip()
    if not s:
        return "1.00x"
    if s.endswith("x"):
        try:
            return f"{float(s[:-1]):.2f}x"
        except ValueError:
            return s
    try:
        return f"{float(s):.2f}x"
    except ValueError:
        return s


@lru_cache(maxsize=512)
def _resolve_tts_cache_path_cached(
    raw_text: str,
    voice_str: str,
    speed_key: str,
    use_chime: bool,
    repeats: int,
    use_outro: bool,
    volume_pct: int,
    cache_dir_str: str,
) -> Path | None:
    clean_text = tts_thai.preprocess_thai_text(raw_text).strip()
    if not clean_text:
        return None
    voice_name = _normalize_voice_name(voice_str)
    clean_text = tts_thai.adjust_polite_particle(clean_text, voice_name).strip()
    if not clean_text:
        return None
    rate_str = tts_thai.resolve_voice_rate(voice_name, speed_key)
    pitch_str = tts_thai.get_voice_pitch(voice_name)
    return tts_thai.get_announcement_cache_path(
        clean_text,
        voice_name,
        speed_key,
        pitch_str,
        use_chime,
        repeats,
        rate_str=rate_str,
        use_outro=use_outro,
    )


def resolve_preset_cache_path(preset: dict[str, Any]) -> Path | None:
    """Compute the deterministic WAV cache path for a preset (uploaded or TTS)."""
    if not preset:
        return None
    if preset.get("is_audio_file"):
        audio_path_str = preset.get("audio_path")
        return Path(audio_path_str) if audio_path_str else None

    raw_text = str(preset.get("text") or "")
    if not raw_text.strip():
        return None

    voice_str = str(preset.get("voice") or "female").strip()
    speed_key = _normalize_speed_key(preset.get("speed", 1.0))
    use_chime = bool(preset.get("use_chime", 1))
    repeats = max(1, min(3, int(preset.get("repeats", 1) or 1)))
    use_outro = bool(preset.get("use_outro", 1))
    vol_pct = tts_thai.get_master_volume_percent()
    cache_dir_str = str(config.AUDIO_CACHE_DIR)

    return _resolve_tts_cache_path_cached(
        raw_text,
        voice_str,
        speed_key,
        use_chime,
        repeats,
        use_outro,
        vol_pct,
        cache_dir_str,
    )


def is_cache_path_shared(
    cache_path: Path | None,
    exclude_preset_id: int | None = None,
    db_path: Path | str | None = None,
) -> bool:
    """Return True if another preset resolves to the same cache_path."""
    if not cache_path:
        return False
    target = str(cache_path.resolve()) if cache_path.exists() else str(cache_path)
    for other in database.list_presets(db_path=db_path):
        if exclude_preset_id is not None and int(other["id"]) == int(exclude_preset_id):
            continue
        other_path = resolve_preset_cache_path(other)
        if not other_path:
            continue
        other_str = str(other_path.resolve()) if other_path.exists() else str(other_path)
        if other_str == target:
            return True
    return False


async def _emit_status(
    callback: Callable[[dict[str, Any]], Awaitable[None]] | None,
    preset: dict[str, Any] | None,
) -> None:
    if not callback or not preset:
        return
    try:
        await callback(
            {
                "type": "preset_audio_status",
                "preset_id": preset["id"],
                "audio_status": preset.get("audio_status", "pending"),
                "duration": float(preset.get("duration") or 0.0),
                "audio_error": preset.get("audio_error"),
                "audio_revision": int(preset.get("audio_revision") or 1),
            }
        )
    except Exception as e:
        logger.debug(f"Status callback error for preset {preset.get('id')}: {e}")


async def _synthesize_preset_revision(
    preset_id: int,
    expected_revision: int,
    status_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Synthesize a preset's audio using single-flight deduplication and revision guard."""
    preset = database.get_preset(preset_id, db_path=db_path)
    if not preset:
        raise ValueError(f"ไม่พบข้อความสำเร็จรูป ID {preset_id}")

    if int(preset.get("audio_revision") or 1) != expected_revision:
        return {"skipped": True, "reason": "stale_revision"}

    if preset.get("is_audio_file"):
        audio_path = preset.get("audio_path")
        if audio_path and Path(audio_path).is_file():
            return {
                "audio_path": audio_path,
                "audio_duration": float(preset.get("duration") or 0.0),
                "is_valid": True,
            }
        raise FileNotFoundError("ไม่พบไฟล์เสียงที่อัปโหลด")

    cache_path = resolve_preset_cache_path(preset)
    cache_key = str(cache_path) if cache_path else f"preset:{preset_id}:rev:{expected_revision}"

    database.update_preset(
        preset_id,
        db_path=db_path,
        audio_status="generating",
        audio_error=None,
    )
    await _emit_status(status_callback, database.get_preset(preset_id, db_path=db_path))

    inflight = _get_inflight_map()
    existing_future = inflight.get(cache_key)
    if existing_future is not None:
        try:
            result = await existing_future
        except BaseException as exc:
            latest = database.get_preset(preset_id, db_path=db_path)
            if latest and int(latest.get("audio_revision") or 1) == expected_revision:
                database.update_preset(
                    preset_id,
                    db_path=db_path,
                    audio_status="error",
                    audio_error=str(exc) or "cancelled",
                )
                await _emit_status(status_callback, database.get_preset(preset_id, db_path=db_path))
            raise
    else:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        inflight[cache_key] = future
        try:
            async with _get_semaphore():
                speed_str = _normalize_speed_key(preset.get("speed", 1.0))
                result = await asyncio.to_thread(
                    tts_thai.synthesize_announcement,
                    text=preset.get("text") or "",
                    voice=preset.get("voice") or "female",
                    speed=speed_str,
                    use_chime=bool(preset.get("use_chime", 1)),
                    repeats=int(preset.get("repeats") or 1),
                    use_outro=bool(preset.get("use_outro", 1)),
                )
            if not future.done():
                future.set_result(result)
        except BaseException as exc:
            if not future.done():
                if isinstance(exc, asyncio.CancelledError):
                    future.cancel()
                else:
                    future.set_exception(exc)
            # Only write error state if revision is still current
            latest = database.get_preset(preset_id, db_path=db_path)
            if latest and int(latest.get("audio_revision") or 1) == expected_revision:
                database.update_preset(
                    preset_id,
                    db_path=db_path,
                    audio_status="error",
                    audio_error=str(exc) or "cancelled",
                )
                await _emit_status(status_callback, database.get_preset(preset_id, db_path=db_path))
            raise
        finally:
            if inflight.get(cache_key) is future:
                inflight.pop(cache_key, None)

    latest = database.get_preset(preset_id, db_path=db_path)
    if latest and int(latest.get("audio_revision") or 1) == expected_revision:
        database.update_preset(
            preset_id,
            db_path=db_path,
            audio_status="ready",
            duration=float(result.get("audio_duration") or 0.0),
            audio_error=None,
        )
        await _emit_status(status_callback, database.get_preset(preset_id, db_path=db_path))

    return result


def enqueue_preset_pregen(
    preset_id: int,
    status_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    db_path: Path | str | None = None,
) -> asyncio.Task[Any] | None:
    """Schedule background audio pre-generation for a preset without blocking the caller."""
    preset = database.get_preset(preset_id, db_path=db_path)
    if not preset or preset.get("is_audio_file"):
        return None
    expected_rev = int(preset.get("audio_revision") or 1)

    async def _runner() -> None:
        try:
            await _synthesize_preset_revision(
                preset_id,
                expected_revision=expected_rev,
                status_callback=status_callback,
                db_path=db_path,
            )
        except Exception as e:
            logger.warning(f"Background pre-gen failed for preset {preset_id}: {e}")

    try:
        task = asyncio.create_task(_runner())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        return task
    except RuntimeError:
        return None


async def ensure_preset_audio_ready(
    preset_id: int,
    status_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Ensure a preset's audio file is ready on disk, awaiting any in-flight synthesis."""
    preset = database.get_preset(preset_id, db_path=db_path)
    if not preset:
        raise ValueError(f"ไม่พบข้อความสำเร็จรูป ID {preset_id}")

    if preset.get("is_audio_file"):
        audio_path_str = preset.get("audio_path")
        if not audio_path_str or not Path(audio_path_str).is_file():
            raise FileNotFoundError("ไม่พบไฟล์เสียงในระบบจัดเก็บ")
        return {
            "audio_path": audio_path_str,
            "audio_duration": float(preset.get("duration") or 0.0),
            "is_valid": True,
        }

    cache_path = resolve_preset_cache_path(preset)
    if cache_path and cache_path.is_file() and cache_path.stat().st_size > 10240:
        dur = float(preset.get("duration") or 0.0)
        if dur <= 0.0:
            try:
                import wave
                with wave.open(str(cache_path), "rb") as wf:
                    dur = round(wf.getnframes() / float(wf.getframerate()), 2)
            except Exception:
                dur = 0.0
        if preset.get("audio_status") != "ready" or float(preset.get("duration") or 0.0) <= 0.0:
            database.update_preset(
                preset_id,
                db_path=db_path,
                audio_status="ready",
                duration=dur,
                audio_error=None,
            )
            await _emit_status(status_callback, database.get_preset(preset_id, db_path=db_path))
        return {
            "audio_path": str(cache_path),
            "audio_duration": dur,
            "is_valid": True,
        }

    expected_rev = int(preset.get("audio_revision") or 1)
    return await _synthesize_preset_revision(
        preset_id,
        expected_revision=expected_rev,
        status_callback=status_callback,
        db_path=db_path,
    )


def verify_preset_audio_state(preset: dict[str, Any]) -> dict[str, Any]:
    if not preset:
        return preset
    item = dict(preset)
    if item.get("is_audio_file"):
        audio_path_str = item.get("audio_path")
        if not audio_path_str or not Path(audio_path_str).is_file():
            item["audio_status"] = "error"
            item["audio_error"] = "ไม่พบไฟล์เสียงต้นฉบับในระบบจัดเก็บ"
        elif item.get("audio_status") in (None, "pending"):
            item["audio_status"] = "ready"
        return item

    cache_path = resolve_preset_cache_path(item)
    if cache_path and cache_path.is_file() and cache_path.stat().st_size > 10240:
        if item.get("audio_status") != "ready":
            item["audio_status"] = "ready"
    elif cache_path and tts_thai.stand_in_path(cache_path).is_file():
        item["audio_status"] = "ready"
    elif item.get("audio_status") == "ready":
        item["audio_status"] = "pending"
    return item


async def reconcile_presets_on_startup(
    status_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    db_path: Path | str | None = None,
) -> None:
    presets = database.list_presets(db_path=db_path)
    for p in presets:
        pid = int(p["id"])
        if p.get("is_audio_file"):
            audio_path_str = p.get("audio_path")
            if not audio_path_str or not Path(audio_path_str).is_file():
                if p.get("audio_status") != "error":
                    database.update_preset(
                        pid,
                        db_path=db_path,
                        audio_status="error",
                        audio_error="ไม่พบไฟล์เสียงต้นฉบับในระบบจัดเก็บ",
                    )
                    await _emit_status(status_callback, database.get_preset(pid, db_path=db_path))
            elif p.get("audio_status") != "ready":
                database.update_preset(pid, db_path=db_path, audio_status="ready", audio_error=None)
                await _emit_status(status_callback, database.get_preset(pid, db_path=db_path))
            continue

        cache_path = resolve_preset_cache_path(p)
        if cache_path and cache_path.is_file() and cache_path.stat().st_size > 10240:
            if p.get("audio_status") != "ready" or float(p.get("duration") or 0.0) <= 0.0:
                dur = float(p.get("duration") or 0.0)
                if dur <= 0.0:
                    try:
                        import wave
                        with wave.open(str(cache_path), "rb") as wf:
                            dur = round(wf.getnframes() / float(wf.getframerate()), 2)
                    except Exception:
                        dur = 0.0
                database.update_preset(pid, db_path=db_path, audio_status="ready", duration=dur, audio_error=None)
                await _emit_status(status_callback, database.get_preset(pid, db_path=db_path))
        else:
            if p.get("audio_status") in ("generating", "ready", None):
                database.update_preset(pid, db_path=db_path, audio_status="pending", audio_error=None)
            enqueue_preset_pregen(pid, status_callback=status_callback, db_path=db_path)
