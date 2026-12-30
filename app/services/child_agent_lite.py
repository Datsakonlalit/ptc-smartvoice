#!/usr/bin/env python3
"""
PTC SmartVoice Auto-PA — Zero-Dependency Child Edge Agent (Python 3.5+ stdlib only).
Designed for low-RAM / legacy-OS Orange Pi boards (e.g., Debian 9 Stretch, 512MB RAM).
Speaks the exact Master PC WebSocket protocol without pip, httpx, or websockets.
"""

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

GPIO_PIN_MAP = {
    "PA6": 6,
    "PA7": 7,
    "PA10": 10,
    "PA18": 18,
    "PA19": 19,
    "PA20": 20,
    "PA21": 21,
}


ENV_FILE = "/etc/ptc-smartvoice-child.env"
# Tells the master which remote commands this agent understands (see app/devices/catalog.py)
CAPABILITIES = ("update_config", "self_test", "reboot")


def _write_env_file(path, updates):
    """Set KEY="value" lines in a systemd EnvironmentFile, keeping every other line."""
    lines = []
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.split("=", 1)[0].strip() not in updates]
    for key in sorted(updates):
        value = " ".join(str(updates[key]).split())
        lines.append('%s="%s"' % (key, value.replace("\\", "\\\\").replace('"', '\\"')))
    tmp_path = path + ".tmp"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp_path, path)


def _build_ws_url(master_http_url, node_id):
    base = master_http_url.rstrip("/")
    base = "wss://" + base[8:] if base.startswith("https://") else "ws://" + base.replace("http://", "", 1)
    return "%s/ws/node/%s" % (base, urllib.parse.quote(node_id, safe=""))


def _read_mac():
    root = "/sys/class/net"
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return ""
    # Only real network cards have a "device" entry; docker/tailscale interfaces do not.
    for name in names:
        if not os.path.exists(os.path.join(root, name, "device")):
            continue
        try:
            with open(os.path.join(root, name, "address"), "r") as fh:
                mac = fh.read().strip().upper()
        except OSError:
            continue
        if mac and mac != "00:00:00:00:00:00":
            return mac
    return ""


def _bcm_gpio_base(root="/sys/class/gpio"):
    """Raspberry Pi kernels from 6.6 number GPIO17 as 512+17, so read the offset from the chip."""
    try:
        chips = sorted(n for n in os.listdir(root) if n.startswith("gpiochip"))
    except OSError:
        return 0
    for chip in chips:
        try:
            with open(os.path.join(root, chip, "label"), "r") as fh:
                if not re.match(r"pinctrl-(bcm|rp1)", fh.read().strip()):
                    continue
            with open(os.path.join(root, chip, "base"), "r") as fh:
                return int(fh.read().strip())
        except (OSError, ValueError):
            continue
    return 0


def _resolve_gpio_num(pin_name):
    raw = str(pin_name or "PA20").strip().upper()
    if re.match(r"^GPIO\d+$", raw):
        return _bcm_gpio_base() + int(raw[4:])
    if raw in GPIO_PIN_MAP:
        return GPIO_PIN_MAP[raw]
    m = re.match(r"^P([A-Z])(\d+)$", raw)
    if m:
        bank = ord(m.group(1)) - ord("A")
        num = int(m.group(2))
        return bank * 32 + num
    if raw.isdigit():
        return int(raw)
    return 20


def _derive_http_url(ws_url):
    if ws_url.startswith("wss://"):
        base = "https://" + ws_url[6:]
    elif ws_url.startswith("ws://"):
        base = "http://" + ws_url[5:]
    else:
        base = ws_url
    idx = base.find("/ws/")
    if idx != -1:
        return base[:idx]
    return base.rstrip("/")


def _read_cpu_temp():
    path = "/sys/class/thermal/thermal_zone0/temp"
    if os.path.isfile(path):
        try:
            with open(path, "r") as fh:
                val = float(fh.read().strip())
                return round(val / 1000.0, 1) if val > 200.0 else round(val, 1)
        except Exception:
            return None
    return None


def _read_disk_free_mb(path):
    try:
        usage = shutil.disk_usage(path)
        return int(usage.free // (1024 * 1024))
    except Exception:
        return 0


def _read_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


class SysfsRelay(object):
    def __init__(self, pin_name="PA20"):
        self.pin_name = str(pin_name or "PA20").strip().upper()
        self.gpio_num = _resolve_gpio_num(self.pin_name)
        self._state = False
        self._gpio_dir = "/sys/class/gpio/gpio%d" % self.gpio_num
        self._setup_sysfs()

    def _setup_sysfs(self):
        if not os.path.isdir("/sys/class/gpio"):
            return
        try:
            if not os.path.isdir(self._gpio_dir):
                with open("/sys/class/gpio/export", "w") as fh:
                    fh.write(str(self.gpio_num))
            dir_file = os.path.join(self._gpio_dir, "direction")
            if os.path.isfile(dir_file):
                with open(dir_file, "w") as fh:
                    fh.write("out")
            self._write_val(False)
        except Exception as exc:
            logging.warning("sysfs init failed for %s: %s", self.pin_name, exc)

    def _write_val(self, val):
        val_file = os.path.join(self._gpio_dir, "value")
        if not os.path.isfile(val_file):
            return False
        try:
            with open(val_file, "w") as fh:
                fh.write("1" if val else "0")
            self._state = bool(val)
            return True
        except Exception as exc:
            logging.warning("sysfs write failed for %s: %s", self.pin_name, exc)
            return False

    def turn_on(self):
        self._write_val(True)

    def turn_off(self):
        self._write_val(False)

    def is_on(self):
        return self._state


class AlsaAudioDriver(object):
    MIXER_CONTROLS = ("Speaker", "PCM", "Headphone", "Master", "Lineout volume control", "Line Out", "DAC")

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._volume = 80
        self._card_idx = 0
        self._mixer_ctrl = None
        self._detect_audio_device()

    def _detect_audio_device(self):
        # Prefer USB Audio card if plugged in (e.g., Orange Pi Lite with USB PnP Sound Device)
        selected_card = 0
        try:
            out = subprocess.check_output(["aplay", "-l"], stderr=subprocess.DEVNULL).decode("utf-8", errors="ignore")
            for line in out.splitlines():
                m = re.match(r"^card\s+(\d+):\s*(.+)$", line.strip(), re.IGNORECASE)
                if m and "usb" in m.group(2).lower():
                    selected_card = int(m.group(1))
                    break
        except Exception:
            pass
        self._card_idx = selected_card
        self._mixer_ctrl = None
        for ctrl in self.MIXER_CONTROLS:
            try:
                out = subprocess.check_output(
                    ["amixer", "-c", str(self._card_idx), "sget", ctrl],
                    stderr=subprocess.DEVNULL,
                ).decode("utf-8", errors="ignore")
                m = re.search(r"\[(\d+)%\]", out)
                if m:
                    self._mixer_ctrl = ctrl
                    self._volume = max(0, min(100, int(m.group(1))))
                    return
            except Exception:
                continue

    def get_volume(self):
        return self._volume

    def set_volume(self, percent):
        pct = max(0, min(100, int(percent)))
        self._volume = pct
        self._detect_audio_device()
        if self._mixer_ctrl:
            try:
                subprocess.call(
                    ["amixer", "-c", str(self._card_idx), "sset", self._mixer_ctrl, "%d%%" % pct, "unmute"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass
        return self._volume

    def play_wav(self, path):
        self.stop_immediately()
        self._detect_audio_device()
        dev = "plughw:%d,0" % self._card_idx
        cmd = ["aplay", "-q", "-D", dev, str(path)]
        proc = None
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with self._lock:
                self._proc = proc
            proc.wait(timeout=300.0)
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        finally:
            if proc is not None:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None

    def stop_immediately(self):
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
        try:
            subprocess.call(["pkill", "-9", "-x", "aplay"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


def _encode_ws_frame(opcode, payload_bytes, mask=True):
    if isinstance(payload_bytes, str):
        payload_bytes = payload_bytes.encode("utf-8")
    first_byte = 0x80 | (opcode & 0x0F)
    length = len(payload_bytes)
    mask_bit = 0x80 if mask else 0x00
    header = bytearray([first_byte])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if mask:
        mask_key = os.urandom(4)
        header.extend(mask_key)
        masked = bytearray(length)
        for i in range(length):
            masked[i] = payload_bytes[i] ^ mask_key[i & 3]
        return bytes(header) + bytes(masked)
    return bytes(header) + payload_bytes


class SimpleWebSocketClient(object):
    def __init__(self, url, headers=None, timeout=15.0):
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self.sock = None
        self._send_lock = threading.Lock()

    def connect(self):
        parsed = urllib.parse.urlparse(self.url)
        use_tls = parsed.scheme == "wss"
        host = parsed.hostname
        port = parsed.port or (443 if use_tls else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = path + "?" + parsed.query

        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        if use_tls:
            ctx = ssl.create_default_context()
            raw_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        raw_sock.settimeout(self.timeout)
        self.sock = raw_sock

        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = host if (port in (80, 443)) else ("%s:%d" % (host, port))
        req_lines = [
            "GET %s HTTP/1.1" % path,
            "Host: %s" % host_header,
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: %s" % sec_key,
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in self.headers.items():
            req_lines.append("%s: %s" % (k, v))
        req_lines.append("")
        req_lines.append("")
        self.sock.sendall("\r\n".join(req_lines).encode("utf-8"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            buf += chunk
            if len(buf) > 65536:
                raise ConnectionError("WebSocket handshake too large")

        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin1")
        status_line = head.splitlines()[0] if head else ""
        if " 101 " not in status_line:
            raise ConnectionError("WebSocket handshake failed: %s" % status_line)

        self._extra = buf.split(b"\r\n\r\n", 1)[1]
        self.sock.settimeout(30.0)

    def _recv_exact(self, n):
        chunks = []
        remaining = n
        if self._extra:
            take = min(len(self._extra), remaining)
            chunks.append(self._extra[:take])
            self._extra = self._extra[take:]
            remaining -= take
        while remaining > 0:
            data = self.sock.recv(remaining)
            if not data:
                raise EOFError("WebSocket closed")
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks)

    def send_text(self, text):
        frame = _encode_ws_frame(0x1, text.encode("utf-8"), mask=True)
        with self._send_lock:
            self.sock.sendall(frame)

    def send_pong(self, payload=b""):
        frame = _encode_ws_frame(0xA, payload, mask=True)
        with self._send_lock:
            self.sock.sendall(frame)

    def recv_text(self):
        while True:
            hdr = self._recv_exact(2)
            b1, b2 = hdr[0], hdr[1]
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length) if length > 0 else b""
            if mask_key:
                arr = bytearray(payload)
                for i in range(len(arr)):
                    arr[i] ^= mask_key[i & 3]
                payload = bytes(arr)

            if opcode == 0x8:
                raise EOFError("WebSocket close frame")
            if opcode == 0x9:
                self.send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                return payload.decode("utf-8", errors="replace")

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


class ChildAgentLite(object):
    RECONNECT_BACKOFF = (1, 2, 5, 15)
    HEARTBEAT_INTERVAL = 10
    RELAY_WATCHDOG_MAX_SEC = 600.0
    RELAY_HARD_MAX_SEC = 1800.0

    def __init__(
        self,
        node_id=None,
        node_name=None,
        master_ws_url=None,
        node_token=None,
        gpio_pin=None,
        cache_dir=None,
        max_cache_bytes=None,
        relay=None,
        audio=None,
        downloader=None,
        env_file=None,
    ):
        self.node_id = node_id or os.getenv("NODE_ID", "zone-1")
        self.node_name = node_name or os.getenv("NODE_NAME", self.node_id)
        self.master_ws_url = master_ws_url or os.getenv(
            "MASTER_WS_URL", "ws://127.0.0.1:8000/ws/node/%s" % self.node_id
        )
        self.master_http_url = _derive_http_url(self.master_ws_url).rstrip("/")
        self.node_token = node_token if node_token is not None else os.getenv("NODE_TOKEN", "")
        self.gpio_pin = gpio_pin or os.getenv("RELAY_GPIO_PIN", "PA20")

        self.cache_dir = cache_dir or os.getenv("AUDIO_CACHE_DIR", "/opt/orangepi-pa/audio_cache")
        if not os.path.isdir(self.cache_dir):
            os.makedirs(self.cache_dir, exist_ok=True)

        if max_cache_bytes is not None:
            self.max_cache_bytes = int(max_cache_bytes)
        else:
            self.max_cache_bytes = int(os.getenv("CHILD_CACHE_MAX_MB", "500")) * 1024 * 1024

        self._relay = relay if relay is not None else SysfsRelay(self.gpio_pin)
        self._audio = audio if audio is not None else AlsaAudioDriver()
        self._downloader = downloader
        self.env_file = env_file or os.getenv("CHILD_ENV_FILE", ENV_FILE)
        self._command_error = ""
        self._stop_flag = threading.Event()
        self.last_emergency_epoch = 0
        self.state = "STANDBY"
        self._play_thread = None
        self._play_gen = 0
        self._play_cancel = threading.Event()
        self._relay_on_since = None
        self._hard_relay_on_since = None
        self._active_ws = None

    def _set_relay(self, on):
        if on:
            self._relay.turn_on()
            now_m = time.monotonic()
            if self._relay_on_since is None:
                self._relay_on_since = now_m
            if self._hard_relay_on_since is None:
                self._hard_relay_on_since = now_m
        else:
            self._relay.turn_off()
            self._relay_on_since = None
            self._hard_relay_on_since = None

    def _emit_heartbeat_now(self):
        ws = self._active_ws
        if ws is not None:
            try:
                ws.send_text(json.dumps(self.build_heartbeat_payload()))
            except Exception:
                pass

    def check_relay_watchdog(self):
        if not self._relay.is_on():
            return False
        now_m = time.monotonic()
        hard_expired = (
            self._hard_relay_on_since is not None
            and (now_m - self._hard_relay_on_since) >= self.RELAY_HARD_MAX_SEC
        )
        idle_expired = (
            self.state not in ("PLAYING", "BROADCASTING", "PRE_WARMING")
            and self._relay_on_since is not None
            and (now_m - self._relay_on_since) >= self.RELAY_WATCHDOG_MAX_SEC
        )
        if hard_expired or idle_expired:
            self._set_relay(False)
            self.state = "STANDBY"
            self._emit_heartbeat_now()
            return True
        return False

    def enforce_cache_lru(self):
        entries = []
        total = 0
        for name in os.listdir(self.cache_dir):
            if not name.endswith(".wav"):
                continue
            full = os.path.join(self.cache_dir, name)
            if not os.path.isfile(full):
                continue
            try:
                st = os.stat(full)
                entries.append((st.st_mtime, st.st_size, full))
                total += st.st_size
            except OSError:
                continue
        entries.sort(key=lambda row: row[0])
        for _, size, path in entries:
            if total <= self.max_cache_bytes:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                continue
        return total

    def _default_download(self, url, headers):
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return resp.read()

    @staticmethod
    def _sha256_file(path):
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def ensure_audio_cached(self, sha256, audio_url):
        if not SHA256_RE.match(sha256):
            raise ValueError("Invalid sha256 digest format")
        target = os.path.join(self.cache_dir, sha256 + ".wav")
        if os.path.isfile(target):
            try:
                if self._sha256_file(target) == sha256:
                    os.utime(target, None)
                    return target
            except OSError:
                pass

        if audio_url.startswith("http://") or audio_url.startswith("https://"):
            full_url = audio_url
        else:
            full_url = "%s/%s" % (self.master_http_url, audio_url.lstrip("/"))
        if "/api/nodes/audio/" in full_url and "sr=" not in full_url:
            sep = "&" if "?" in full_url else "?"
            full_url = "%s%ssr=0" % (full_url, sep)

        headers = {"X-Node-Token": self.node_token}
        downloader = self._downloader or self._default_download
        data = downloader(full_url, headers)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError("SHA-256 verification failed")

        tmp_path = target + ".tmp"
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, target)
        self.enforce_cache_lru()
        return target

    def sync_clock_if_drifted(self, server_epoch):
        drift = abs(float(server_epoch) - time.time())
        if drift > 2.0 and os.name != "nt":
            try:
                subprocess.call(["date", "-s", "@%d" % int(server_epoch)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.call(["hwclock", "-w"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception:
                return False
        return False

    def _send_cmd_error(self, cmd, sha, exc, job_id=""):
        ws = self._active_ws
        if ws is not None:
            payload = {"event": "error", "cmd": cmd, "sha256": sha, "error": str(exc)}
            if job_id:
                payload["job_id"] = job_id
            try:
                ws.send_text(json.dumps(payload))
            except Exception:
                pass

    def _apply_config(self, frame):
        """Rename this board or move it to another master. A new address is tried before it is saved."""
        unsupported = sorted(set(frame) - {"cmd", "no_reboot", "node_name", "node_id", "master_host", "master_port", "node_token"})
        if unsupported:
            raise ValueError("not supported on Pi: " + ", ".join(unsupported))
        if self.state != "STANDBY":
            raise ValueError("board is busy: " + self.state)
        name = str(frame.get("node_name") or self.node_name)
        node_id = str(frame.get("node_id") or self.node_id)
        token = str(frame.get("node_token") or self.node_token)
        current = urllib.parse.urlparse(self.master_http_url)
        host = str(frame.get("master_host") or current.hostname)
        port = int(frame.get("master_port") or (current.port if not frame.get("master_host") else 0) or 0)
        if not port:
            port = 443 if (host.endswith(".ts.net") or current.scheme == "https") else 8000
        scheme = "https" if port == 443 else "http"
        http_url = "%s://%s%s" % (scheme, host, "" if port == 443 else ":%d" % port)
        ws_url = _build_ws_url(http_url, node_id)
        reconnect = ws_url != self.master_ws_url or token != self.node_token
        if reconnect:
            probe = SimpleWebSocketClient(ws_url, headers={"X-Node-Token": token}, timeout=8.0)
            try:
                probe.connect()
            finally:
                probe.close()
        _write_env_file(self.env_file, {
            "NODE_ID": node_id, "NODE_NAME": name, "MASTER_WS_URL": ws_url, "NODE_TOKEN": token,
        })
        self.node_name = name
        if reconnect:
            self._stop_flag.set()  # systemd starts the agent again with the new settings

    def _self_test(self):
        """Click the relay for 1.5 s, like the ESP32 firmware does."""
        if self.state != "STANDBY":
            raise ValueError("board is busy: " + self.state)
        if self._relay.is_on():
            return
        cancel_ev = threading.Event()
        self._play_cancel = cancel_ev
        self._play_gen += 1
        gen = self._play_gen
        self._set_relay(True)
        self._emit_heartbeat_now()

        def _finish():
            cancel_ev.wait(1.5)
            if gen == self._play_gen:
                self._set_relay(False)
                self._emit_heartbeat_now()

        threading.Thread(target=_finish, daemon=True).start()

    def _reboot(self):
        self._play_gen += 1
        self._play_cancel.set()
        self._audio.stop_immediately()
        self._set_relay(False)
        subprocess.check_call(["systemctl", "reboot"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def handle_command(self, frame):
        cmd = str(frame.get("cmd", "")).strip()
        self._command_error = ""

        if cmd in CAPABILITIES:
            action = {"update_config": lambda: self._apply_config(frame), "self_test": self._self_test, "reboot": self._reboot}[cmd]
            try:
                action()
            except Exception as exc:
                self._command_error = str(exc) or exc.__class__.__name__
                return False
            return True

        if cmd == "emergency_stop":
            epoch = int(frame.get("epoch", 0))
            if epoch > self.last_emergency_epoch:
                self.last_emergency_epoch = epoch
            self._play_gen += 1
            self._play_cancel.set()
            self._audio.stop_immediately()
            self._set_relay(False)
            self.state = "STANDBY"
            self._emit_heartbeat_now()
            return True

        if cmd == "prepare":
            epoch = int(frame.get("epoch", self.last_emergency_epoch))
            if epoch < self.last_emergency_epoch:
                return False
            if frame.get("prewarm", True):
                self._set_relay(True)
            sha = str(frame.get("sha256", "")).strip()
            if sha:
                audio_url = str(frame.get("audio_url") or ("/api/nodes/audio/%s" % sha))
                try:
                    self.ensure_audio_cached(sha, audio_url)
                except Exception as exc:
                    self._send_cmd_error(cmd, sha, exc)
                    return False
            self.state = "PRE_WARMING"
            self._emit_heartbeat_now()
            return True

        if cmd == "play_now":
            epoch = int(frame.get("epoch", self.last_emergency_epoch))
            if epoch < self.last_emergency_epoch:
                return False
            sha = str(frame.get("sha256", "")).strip()
            audio_url = str(frame.get("audio_url") or ("/api/nodes/audio/%s" % sha))
            job_id = str(frame.get("job_id") or "").strip()
            try:
                audio_path = self.ensure_audio_cached(sha, audio_url)
            except Exception as exc:
                self._send_cmd_error(cmd, sha, exc, job_id=job_id)
                return False
            if epoch < self.last_emergency_epoch:
                return False
            prewarm_sec = max(0.0, float(frame.get("prewarm_sec") or 0.0))
            has_cooldown = "cooldown_sec" in frame and frame.get("cooldown_sec") is not None
            cooldown_sec = max(0.0, float(frame.get("cooldown_sec") or 0.0))
            self._play_cancel.set()
            cancel_ev = threading.Event()
            self._play_cancel = cancel_ev
            self._play_gen += 1
            gen = self._play_gen
            self._set_relay(True)
            self.state = "PRE_WARMING" if prewarm_sec > 0 else "BROADCASTING"
            self._emit_heartbeat_now()

            def _play_worker():
                try:
                    if prewarm_sec > 0:
                        if cancel_ev.wait(prewarm_sec) or gen != self._play_gen or epoch < self.last_emergency_epoch:
                            return
                    if gen != self._play_gen or epoch < self.last_emergency_epoch:
                        return
                    self.state = "BROADCASTING"
                    self._emit_heartbeat_now()
                    self._audio.play_wav(audio_path)
                    if gen == self._play_gen and epoch >= self.last_emergency_epoch:
                        ws = self._active_ws
                        if ws is not None:
                            try:
                                ws.send_text(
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
                                self._emit_heartbeat_now()
                                if cancel_ev.wait(cooldown_sec):
                                    return
                                if (
                                    gen == self._play_gen
                                    and epoch >= self.last_emergency_epoch
                                    and self.state == "COOLDOWN"
                                ):
                                    self._set_relay(False)
                            else:
                                self._set_relay(False)
                finally:
                    if gen == self._play_gen and self.state in ("PRE_WARMING", "BROADCASTING", "COOLDOWN"):
                        self.state = "STANDBY"
                        if self._relay.is_on() is True:
                            now_m = time.monotonic()
                            if self._relay_on_since is None:
                                self._relay_on_since = now_m
                            if self._hard_relay_on_since is None:
                                self._hard_relay_on_since = now_m
                        else:
                            self._relay_on_since = None
                            self._hard_relay_on_since = None
                        self._emit_heartbeat_now()

            self._play_thread = threading.Thread(target=_play_worker, daemon=True)
            self._play_thread.start()
            return True

        if cmd == "relay_manual":
            desired = int(frame.get("state", 0))
            self._set_relay(desired == 1)
            self._emit_heartbeat_now()
            return True

        if cmd == "set_volume":
            vol = int(frame.get("volume", 80))
            if hasattr(self._audio, "set_volume"):
                self._audio.set_volume(vol)
            self._emit_heartbeat_now()
            return True

        if cmd in ("time_sync", "heartbeat_ack"):
            server_epoch = frame.get("server_time_epoch")
            if server_epoch is not None:
                return self.sync_clock_if_drifted(float(server_epoch))
            return False

        return False

    def build_register_payload(self):
        cached = []
        for name in os.listdir(self.cache_dir):
            if name.endswith(".wav"):
                stem = name[:-4]
                if SHA256_RE.match(stem):
                    cached.append(stem)
        return {
            "event": "register",
            "node_id": self.node_id,
            "name": self.node_name,
            "gpio_pin": self.gpio_pin,
            "mac": _read_mac(),
            "capabilities": list(CAPABILITIES),
            "cached_hashes": cached,
            "app_version": "3.2.0-lite",
            "fw_version": "3.2.0",
        }

    def build_heartbeat_payload(self):
        vol = self._audio.get_volume() if hasattr(self._audio, "get_volume") else 80
        return {
            "event": "heartbeat",
            "relay": 1 if self._relay.is_on() else 0,
            "state": self.state,
            "cpu_temp": _read_cpu_temp(),
            "disk_free_mb": _read_disk_free_mb(self.cache_dir),
            "ip": _read_local_ip(),
            "volume": vol,
            "fw_version": "3.2.0",
            "epoch": self.last_emergency_epoch,
        }

    def run_forever(self):
        attempt = 0
        stop_flag = self._stop_flag

        def _sig_handler(signum, frame):
            stop_flag.set()

        signal.signal(signal.SIGTERM, _sig_handler)
        signal.signal(signal.SIGINT, _sig_handler)

        while not stop_flag.is_set():
            ws = SimpleWebSocketClient(
                self.master_ws_url,
                headers={"X-Node-Token": self.node_token},
            )
            conn_closed = threading.Event()
            try:
                ws.connect()
                self._active_ws = ws
                attempt = 0
                sys.stdout.write("[PTC-CHILD-LITE] Connected to %s as %s\n" % (self.master_ws_url, self.node_id))
                sys.stdout.flush()
                ws.send_text(json.dumps(self.build_register_payload()))
                ws.send_text(json.dumps(self.build_heartbeat_payload()))

                def _hb_loop():
                    while not stop_flag.is_set() and not conn_closed.is_set():
                        if conn_closed.wait(self.HEARTBEAT_INTERVAL):
                            break
                        if stop_flag.is_set():
                            break
                        self.check_relay_watchdog()
                        try:
                            ws.send_text(json.dumps(self.build_heartbeat_payload()))
                        except Exception:
                            conn_closed.set()
                            break

                hb_thread = threading.Thread(target=_hb_loop, daemon=True)
                hb_thread.start()

                while not stop_flag.is_set() and not conn_closed.is_set():
                    try:
                        raw = ws.recv_text()
                    except socket.timeout:
                        continue
                    try:
                        frame = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(frame, dict):
                        continue
                    ok = self.handle_command(frame)
                    cmd = frame.get("cmd")
                    if cmd == "emergency_stop":
                        ws.send_text(json.dumps({"event": "stopped", "epoch": self.last_emergency_epoch, "relay": 0}))
                    elif cmd not in ("time_sync", "heartbeat_ack"):
                        reply = {"event": "ack", "cmd": cmd, "ok": ok, "epoch": self.last_emergency_epoch}
                        if self._command_error:
                            reply["error"] = self._command_error
                        ws.send_text(json.dumps(reply))
            except Exception as exc:
                sys.stderr.write("[PTC-CHILD-LITE] Disconnected: %s\n" % exc)
                sys.stderr.flush()
            finally:
                self._active_ws = None
                conn_closed.set()
                ws.close()
                self.check_relay_watchdog()

            if stop_flag.is_set():
                break
            delay = self.RECONNECT_BACKOFF[min(attempt, len(self.RECONNECT_BACKOFF) - 1)]
            attempt += 1
            stop_flag.wait(delay)


def pair_with_master(master_url, code, env_file, gpio_pin, cache_dir):
    """Trade a one-time code from the web page for this board's settings, and save them."""
    device_id = _read_mac() or socket.gethostname()
    req = urllib.request.Request(
        master_url.rstrip("/") + "/api/devices/claim",
        data=json.dumps({"code": code, "device_id": device_id}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            cfg = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail")
        except Exception:
            detail = None
        raise SystemExit("จับคู่ไม่สำเร็จ: %s" % (detail or exc))
    except (urllib.error.URLError, OSError) as exc:
        raise SystemExit("ติดต่อเครื่องแม่ %s ไม่ได้: %s" % (master_url, exc))
    _write_env_file(env_file, {
        "NODE_ROLE": "child",
        "NODE_ID": cfg["node_id"],
        "NODE_NAME": cfg["node_name"],
        "NODE_TOKEN": cfg["node_token"],
        "MASTER_WS_URL": _build_ws_url(master_url, cfg["node_id"]),
        "RELAY_GPIO_PIN": cfg.get("gpio_pin") or gpio_pin,
        "AUDIO_CACHE_DIR": cache_dir,
    })
    print("จับคู่แล้ว: %s (%s)" % (cfg["node_name"], cfg["node_id"]))


if __name__ == "__main__":
    if "--pair" in sys.argv:
        import argparse

        cli = argparse.ArgumentParser()
        cli.add_argument("--pair", nargs=2, metavar=("MASTER_URL", "CODE"), required=True)
        cli.add_argument("--env", default=ENV_FILE)
        cli.add_argument("--pin", default="PA20")
        cli.add_argument("--cache", default="/opt/orangepi-pa/audio_cache")
        args = cli.parse_args()
        pair_with_master(args.pair[0], args.pair[1], args.env, args.pin, args.cache)
    else:
        ChildAgentLite().run_forever()
