import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
from typing import Any, Awaitable, Callable

import httpx

from app.audio.audio_driver import AudioDriver
from app.core import config
from app.hardware.gpio_relay import GPIORelayController

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _derive_http_url(ws_url: str) -> str:
    if ws_url.startswith("wss://"):
        base = "https://" + ws_url[len("wss://") :]
    elif ws_url.startswith("ws://"):
        base = "http://" + ws_url[len("ws://") :]
    else:
        base = ws_url
    idx = base.find("/ws/")
    if idx != -1:
        return base[:idx]
    return base.rstrip("/")


def _read_cpu_temp() -> float | None:
    thermal_path = Path("/sys/class/thermal/thermal_zone0/temp")
    if thermal_path.exists():
        try:
            raw = thermal_path.read_text(encoding="utf-8").strip()
            return round(float(raw) / 1000.0, 1)
        except (OSError, ValueError):
            return None
    return None


def _read_disk_free_mb(path: Path) -> int:
    try:
        usage = shutil.disk_usage(path)
        return int(usage.free // (1024 * 1024))
    except OSError:
        return 0


def _read_local_ip() -> str:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


class ChildEdgeAgent:
    RECONNECT_BACKOFF_SECONDS: tuple[int, ...] = (1, 2, 5, 15)
    HEARTBEAT_INTERVAL_SECONDS: int = 10
    OFFLINE_FALLBACK_SECONDS: float = 60.0
    DEFAULT_MAX_CACHE_BYTES: int = 500 * 1024 * 1024
    DOWNLOAD_TIMEOUT_SECONDS: float = 15.0
    DOWNLOAD_MAX_RETRIES: int = 2
    CLOCK_DRIFT_THRESHOLD_SECONDS: float = 2.0

    def __init__(
        self,
        node_id: str | None = None,
        node_name: str | None = None,
        master_ws_url: str | None = None,
        master_http_url: str | None = None,
        node_token: str | None = None,
        gpio_pin: str | None = None,
        cache_dir: Path | str | None = None,
        max_cache_bytes: int | None = None,
        relay: Any = None,
        audio_driver: Any = None,
        downloader: Callable[[str, dict[str, str]], Awaitable[bytes]] | None = None,
        download_timeout: float | None = None,
        download_max_retries: int | None = None,
        clock_drift_threshold_sec: float | None = None,
        clock_setter: Callable[[float], None] | None = None,
    ) -> None:
        runtime_cfg: dict[str, Any] = {}
        if hasattr(config, "load_runtime_config"):
            runtime_cfg = config.load_runtime_config()

        self.node_id = node_id or runtime_cfg.get("node_id") or os.getenv("NODE_ID", "zone-1")
        self.node_name = node_name or runtime_cfg.get("node_name") or os.getenv("NODE_NAME", self.node_id)
        self.master_ws_url = (
            master_ws_url
            or runtime_cfg.get("master_ws_url")
            or os.getenv("MASTER_WS_URL", f"ws://127.0.0.1:8000/ws/node/{self.node_id}")
        )
        self.master_http_url = (master_http_url or _derive_http_url(self.master_ws_url)).rstrip("/")
        self.node_token = node_token if node_token is not None else (runtime_cfg.get("node_token") or os.getenv("NODE_TOKEN", ""))
        self.gpio_pin = gpio_pin or runtime_cfg.get("gpio_pin_name") or config.GPIO_PIN_NAME

        self.cache_dir = Path(cache_dir) if cache_dir is not None else Path(config.AUDIO_CACHE_DIR)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        if max_cache_bytes is not None:
            self.max_cache_bytes = int(max_cache_bytes)
        else:
            cache_mb = int(runtime_cfg.get("child_cache_max_mb") or os.getenv("CHILD_CACHE_MAX_MB", "500"))
            self.max_cache_bytes = cache_mb * 1024 * 1024

        self._relay = relay
        self._audio_driver = audio_driver
        self._downloader = downloader
        self.download_timeout = float(
            self.DOWNLOAD_TIMEOUT_SECONDS if download_timeout is None else download_timeout
        )
        self.download_max_retries = max(
            0, int(self.DOWNLOAD_MAX_RETRIES if download_max_retries is None else download_max_retries)
        )
        self._download_locks: dict[str, asyncio.Lock] = {}
        self.clock_drift_threshold_sec: float = float(
            self.CLOCK_DRIFT_THRESHOLD_SECONDS
            if clock_drift_threshold_sec is None
            else clock_drift_threshold_sec
        )
        self._clock_setter = clock_setter
        self.last_clock_drift_sec: float = 0.0

        self.last_emergency_epoch: int = 0
        self.state: str = "STANDBY"
        self._connected: bool = False
        self._disconnected_since: float | None = None
        self._playback_task: asyncio.Task[Any] | None = None
        self._playback_gen: int = 0
        self._active_ws: Any = None

    def _get_relay(self) -> Any:
        if self._relay is None:
            profile = config.GPIO_PROFILES.get(self.gpio_pin, config.GPIO_PROFILES[config.GPIO_PIN_NAME])
            self._relay = GPIORelayController(
                pin_name=str(profile["pin_name"]),
                line_offset=int(profile["line_offset"]),
            )
        return self._relay

    def _get_audio_driver(self) -> Any:
        if self._audio_driver is None:
            self._audio_driver = AudioDriver()
        return self._audio_driver

    def next_backoff_delay(self, attempt: int) -> int:
        idx = min(max(int(attempt), 0), len(self.RECONNECT_BACKOFF_SECONDS) - 1)
        return self.RECONNECT_BACKOFF_SECONDS[idx]

    def mark_connected(self, now: float | None = None) -> None:
        self._connected = True
        self._disconnected_since = None

    def mark_disconnected(self, now: float | None = None) -> None:
        self._connected = False
        if self._disconnected_since is None:
            self._disconnected_since = time.monotonic() if now is None else float(now)

    def is_offline_fallback_active(self, now: float | None = None) -> bool:
        if self._connected or self._disconnected_since is None:
            return False
        current = time.monotonic() if now is None else float(now)
        return (current - self._disconnected_since) > self.OFFLINE_FALLBACK_SECONDS

    def _apply_system_clock(self, server_time_epoch: float) -> None:
        if self._clock_setter is not None:
            self._clock_setter(float(server_time_epoch))
            return
        if config.IS_WINDOWS:
            return
        epoch_int = int(server_time_epoch)
        try:
            subprocess.run(
                ["sudo", "-n", "date", "-s", f"@{epoch_int}"],
                check=False,
                capture_output=True,
                timeout=5,
            )
            subprocess.run(
                ["sudo", "-n", "hwclock", "-w"],
                check=False,
                capture_output=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def sync_clock_if_drifted(
        self,
        server_time_epoch: float,
        now_epoch: float | None = None,
    ) -> bool:
        current_now = time.time() if now_epoch is None else float(now_epoch)
        drift = abs(float(server_time_epoch) - current_now)
        self.last_clock_drift_sec = drift
        if drift > self.clock_drift_threshold_sec:
            self._apply_system_clock(float(server_time_epoch))
            return True
        return False

    def enforce_cache_lru(self) -> int:
        entries: list[tuple[float, int, Path]] = []
        total_bytes = 0
        for item in self.cache_dir.glob("*.wav"):
            if not item.is_file():
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, item))
            total_bytes += st.st_size

        entries.sort(key=lambda row: row[0])
        for _, size, path in entries:
            if total_bytes <= self.max_cache_bytes:
                break
            try:
                path.unlink()
                total_bytes -= size
            except OSError:
                continue

        return total_bytes

    async def _default_download(self, url: str, headers: dict[str, str]) -> bytes:
        async with httpx.AsyncClient(timeout=self.download_timeout) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            return resp.content

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    async def ensure_audio_cached(self, sha256: str, audio_url: str) -> Path:
        if not SHA256_RE.fullmatch(sha256):
            raise ValueError("Invalid sha256 digest format")

        lock = self._download_locks.get(sha256)
        if lock is None:
            lock = asyncio.Lock()
            self._download_locks[sha256] = lock

        try:
            async with lock:
                target = self.cache_dir / f"{sha256}.wav"
                if target.is_file():
                    try:
                        existing_digest = self._sha256_file(target)
                        if existing_digest == sha256:
                            os.utime(target, None)
                            return target
                    except OSError:
                        pass

                if audio_url.startswith("http://") or audio_url.startswith("https://"):
                    full_url = audio_url
                else:
                    full_url = f"{self.master_http_url}/{audio_url.lstrip('/')}"
                # Request original 44.1kHz WAV (sr=0) so SHA-256 matches audio_sha256 even on Master Lite (22050Hz default)
                if "/api/nodes/audio/" in full_url and "sr=" not in full_url:
                    sep = "&" if "?" in full_url else "?"
                    full_url = f"{full_url}{sep}sr=0"

                headers = {"X-Node-Token": self.node_token}
                downloader = self._downloader or self._default_download
                last_error: Exception | None = None

                for attempt in range(self.download_max_retries + 1):
                    tmp_path = self.cache_dir / f"{sha256}.wav.tmp"
                    try:
                        data = await asyncio.wait_for(
                            downloader(full_url, headers),
                            timeout=self.download_timeout,
                        )
                        tmp_path.write_bytes(data)
                        actual_digest = self._sha256_file(tmp_path)
                        if actual_digest != sha256:
                            raise ValueError("SHA-256 verification failed")
                        os.replace(tmp_path, target)
                        self.enforce_cache_lru()
                        return target
                    except Exception as exc:
                        last_error = exc
                        if isinstance(exc, ValueError):
                            break
                        if attempt < self.download_max_retries:
                            await asyncio.sleep(0.05 * (attempt + 1))
                    finally:
                        if tmp_path.exists():
                            try:
                                tmp_path.unlink()
                            except OSError:
                                pass

                if last_error is not None:
                    raise last_error
                raise RuntimeError("Audio download failed")
        finally:
            if not lock.locked():
                self._download_locks.pop(sha256, None)

    def _stop_audio_driver(self, audio: Any) -> None:
        if hasattr(audio, "stop_audio"):
            audio.stop_audio()
        elif hasattr(audio, "stop_immediately"):
            audio.stop_immediately()

    async def _send_cmd_error(self, cmd: str, sha: str, exc: Exception, job_id: str = "") -> None:
        ws = self._active_ws
        if ws is not None and hasattr(ws, "send"):
            payload: dict[str, Any] = {"event": "error", "cmd": cmd, "sha256": sha, "error": str(exc)}
            if job_id:
                payload["job_id"] = job_id
            try:
                await ws.send(json.dumps(payload))
            except Exception:
                pass

    async def handle_command(self, frame: dict[str, Any]) -> bool:
        cmd = str(frame.get("cmd", "")).strip()

        if cmd == "emergency_stop":
            epoch = int(frame.get("epoch", 0))
            if epoch > self.last_emergency_epoch:
                self.last_emergency_epoch = epoch
            self._playback_gen += 1
            if self._playback_task is not None and not self._playback_task.done():
                self._playback_task.cancel()
            self._stop_audio_driver(self._get_audio_driver())
            self._get_relay().turn_off()
            self.state = "STANDBY"
            return True

        if cmd == "prepare":
            epoch = int(frame.get("epoch", self.last_emergency_epoch))
            if epoch < self.last_emergency_epoch:
                return False
            if frame.get("prewarm", True):
                self._get_relay().turn_on()
            sha = str(frame.get("sha256", "")).strip()
            if sha:
                audio_url = str(frame.get("audio_url") or f"/api/nodes/audio/{sha}")
                try:
                    await self.ensure_audio_cached(sha, audio_url)
                except Exception as exc:
                    await self._send_cmd_error(cmd, sha, exc)
                    return False
            self.state = "PRE_WARMING"
            return True

        if cmd == "play_now":
            epoch = int(frame.get("epoch", self.last_emergency_epoch))
            if epoch < self.last_emergency_epoch:
                return False
            sha = str(frame.get("sha256", "")).strip()
            audio_url = str(frame.get("audio_url") or f"/api/nodes/audio/{sha}")
            job_id = str(frame.get("job_id") or "").strip()
            try:
                audio_path = await self.ensure_audio_cached(sha, audio_url)
            except Exception as exc:
                await self._send_cmd_error(cmd, sha, exc, job_id=job_id)
                return False
            if epoch < self.last_emergency_epoch:
                return False
            self._get_relay().turn_on()
            audio_driver = self._get_audio_driver()
            prewarm_sec = max(0.0, float(frame.get("prewarm_sec") or 0.0))
            has_cooldown = "cooldown_sec" in frame and frame.get("cooldown_sec") is not None
            cooldown_sec = max(0.0, float(frame.get("cooldown_sec") or 0.0))

            if self._playback_task is not None and not self._playback_task.done():
                self._playback_task.cancel()
                self._stop_audio_driver(audio_driver)
            self._playback_gen += 1
            gen = self._playback_gen
            self.state = "PRE_WARMING" if prewarm_sec > 0 else "BROADCASTING"

            async def _run_playback() -> None:
                try:
                    if prewarm_sec > 0:
                        await asyncio.sleep(prewarm_sec)
                        if gen != self._playback_gen or epoch < self.last_emergency_epoch:
                            return
                    self.state = "BROADCASTING"
                    await asyncio.to_thread(audio_driver.play_wav, str(audio_path))
                    while hasattr(audio_driver, "is_playing"):
                        playing = await asyncio.to_thread(audio_driver.is_playing)
                        if playing is not True:
                            break
                        if gen != self._playback_gen or epoch < self.last_emergency_epoch:
                            return
                        await asyncio.sleep(0.05)

                    if gen == self._playback_gen and epoch >= self.last_emergency_epoch:
                        ws = self._active_ws
                        if ws is not None and hasattr(ws, "send"):
                            try:
                                await ws.send(
                                    json.dumps(
                                        {
                                            "event": "playback_done",
                                            "job_id": job_id,
                                            "epoch": epoch,
                                        }
                                    )
                                )
                            except Exception:
                                pass
                        if has_cooldown:
                            if cooldown_sec > 0:
                                self.state = "COOLDOWN"
                                await asyncio.sleep(cooldown_sec)
                                if (
                                    gen == self._playback_gen
                                    and epoch >= self.last_emergency_epoch
                                    and self.state == "COOLDOWN"
                                ):
                                    self._get_relay().turn_off()
                            else:
                                self._get_relay().turn_off()
                finally:
                    if gen == self._playback_gen and self.state in ("PRE_WARMING", "BROADCASTING", "COOLDOWN"):
                        self.state = "STANDBY"

            self._playback_task = asyncio.create_task(_run_playback())
            await asyncio.sleep(0)
            return True

        if cmd == "relay_manual":
            desired = int(frame.get("state", 0))
            if desired == 1:
                self._get_relay().turn_on()
            else:
                self._get_relay().turn_off()
            return True

        if cmd in ("time_sync", "heartbeat_ack"):
            server_epoch = frame.get("server_time_epoch")
            if server_epoch is None:
                return False
            return self.sync_clock_if_drifted(float(server_epoch))

        return False

    def build_register_payload(self) -> dict[str, Any]:
        cached_hashes = [
            p.stem
            for p in self.cache_dir.glob("*.wav")
            if p.is_file() and SHA256_RE.fullmatch(p.stem)
        ]
        return {
            "event": "register",
            "node_id": self.node_id,
            "name": self.node_name,
            "gpio_pin": self.gpio_pin,
            "cached_hashes": cached_hashes,
            "app_version": config.APP_VERSION,
            "fw_version": config.LATEST_CHILD_FW_VERSION,
        }

    def build_heartbeat_payload(self) -> dict[str, Any]:
        relay_state = 1 if self._get_relay().is_on() else 0
        return {
            "event": "heartbeat",
            "relay": relay_state,
            "state": self.state,
            "cpu_temp": _read_cpu_temp(),
            "disk_free_mb": _read_disk_free_mb(self.cache_dir),
            "ip": _read_local_ip(),
            "fw_version": config.LATEST_CHILD_FW_VERSION,
            "epoch": self.last_emergency_epoch,
        }

    async def _heartbeat_loop(self, ws: Any, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await asyncio.sleep(self.HEARTBEAT_INTERVAL_SECONDS)
            if stop_event.is_set():
                break
            await ws.send(json.dumps(self.build_heartbeat_payload()))

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        import websockets

        stopper = stop_event or asyncio.Event()
        attempt = 0

        while not stopper.is_set():
            hb_task: asyncio.Task[Any] | None = None
            try:
                async with websockets.connect(
                    self.master_ws_url,
                    additional_headers={"X-Node-Token": self.node_token},
                ) as ws:
                    attempt = 0
                    self._active_ws = ws
                    self.mark_connected()
                    await ws.send(json.dumps(self.build_register_payload()))
                    hb_task = asyncio.create_task(self._heartbeat_loop(ws, stopper))

                    async for raw_message in ws:
                        if stopper.is_set():
                            break
                        try:
                            frame = json.loads(raw_message)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(frame, dict):
                            continue
                        ok = await self.handle_command(frame)
                        cmd = frame.get("cmd")
                        if cmd == "emergency_stop":
                            await ws.send(
                                json.dumps(
                                    {
                                        "event": "stopped",
                                        "epoch": self.last_emergency_epoch,
                                        "relay": 0,
                                    }
                                )
                            )
                        elif cmd not in ("time_sync", "heartbeat_ack"):
                            await ws.send(
                                json.dumps(
                                    {
                                        "event": "ack",
                                        "cmd": cmd,
                                        "ok": ok,
                                        "epoch": self.last_emergency_epoch,
                                    }
                                )
                            )
            except Exception:
                self.mark_disconnected()
            finally:
                self._active_ws = None
                if hb_task is not None:
                    hb_task.cancel()
                    try:
                        await hb_task
                    except asyncio.CancelledError:
                        pass

            if stopper.is_set():
                break
            delay = self.next_backoff_delay(attempt)
            attempt += 1
            try:
                await asyncio.wait_for(stopper.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass


if __name__ == "__main__":
    asyncio.run(ChildEdgeAgent().run_forever())
