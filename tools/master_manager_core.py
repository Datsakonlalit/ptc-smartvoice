from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request
import zipfile

_SERVER_PROC: subprocess.Popen[Any] | None = None

ORDERED_ENV_KEYS: tuple[str, ...] = (
    "NODE_ROLE",
    "TAILSCALE_HOSTNAME",
    "RELAY_GPIO_PIN",
    "PA_API_KEY",
    "NODE_TOKEN",
    "SESSION_SECRET",
    "ADMIN_USERNAME",
    "ADMIN_PASSWORD",
)

TASK_NAME = "PTC-SmartVoice-Master"


def _read_local_versions() -> tuple[str, str]:
    master_ver = "3.2.0"
    child_ver = "3.2.0"
    cfg_file = Path(__file__).resolve().parent.parent / "app" / "core" / "config.py"
    try:
        if cfg_file.is_file():
            txt = cfg_file.read_text(encoding="utf-8")
            m1 = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', txt, re.M)
            m2 = re.search(r'^LATEST_CHILD_FW_VERSION\s*=\s*["\']([^"\']+)["\']', txt, re.M)
            if m1:
                master_ver = m1.group(1).strip()
            if m2:
                child_ver = m2.group(1).strip()
    except Exception:
        pass
    return master_ver, child_ver


LOCAL_MASTER_VERSION, LOCAL_CHILD_FW_VERSION = _read_local_versions()


def _subprocess_hidden_kwargs() -> dict[str, Any]:
    """Hide console popup windows on Windows subprocess invocations."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def generate_secret(nbytes: int = 24) -> str:
    return secrets.token_hex(nbytes)


def read_env_file(env_path: Path | str) -> dict[str, str]:
    path = Path(env_path)
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def write_env_file(env_path: Path | str, data: dict[str, str]) -> Path:
    path = Path(env_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    seen: set[str] = set()
    for key in ORDERED_ENV_KEYS:
        if key in data:
            lines.append(f"{key}={data[key]}")
            seen.add(key)
    for key, value in data.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def get_local_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip:
                return ip
    except OSError:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def _quote_shell_arg(value: str) -> str:
    s = str(value).replace("\r", "").replace("\n", "")
    if re.search(r'["\'$`\\!;|&<>(){}*?]', s):
        return shlex.quote(s)
    return f'"{s}"'


def build_child_install_command(
    zone_name: str,
    master_host: str,
    node_token: str,
    gpio_pin: str = "PA20",
    ts_authkey: str = "",
    network_mode: str = "tailscale",
) -> str:
    safe_zone = zone_name.strip()
    safe_host = master_host.strip()
    safe_token = node_token.strip()
    safe_pin = (gpio_pin or "PA20").strip()
    safe_mode = (network_mode or "tailscale").strip().lower()
    if safe_mode not in ("lan", "tailscale", "funnel"):
        safe_mode = "tailscale"
    parts = [
        "sudo bash install_child.sh",
        f"--zone {_quote_shell_arg(safe_zone)}",
        f"--master {_quote_shell_arg(safe_host)}",
        f"--token {_quote_shell_arg(safe_token)}",
        f"--pin {_quote_shell_arg(safe_pin)}",
    ]
    if safe_mode != "tailscale":
        parts.append(f"--mode {_quote_shell_arg(safe_mode)}")
    clean_ts = ts_authkey.strip()
    if clean_ts and safe_mode == "tailscale":
        parts.append(f"--ts-authkey {_quote_shell_arg(clean_ts)}")
    return " ".join(parts)


def create_desktop_shortcut(base_dir: Path | str) -> dict[str, Any]:
    import base64

    root = Path(base_dir).resolve()
    target_bat = root / "setup" / "master-pc-windows" / "PTC_SmartVoice_Desktop_Setup.bat"
    icon_path = root / "static" / "ptc_remote_setup.ico"
    if not icon_path.is_file():
        icon_path = root / "static" / "ptc_logo.ico"
    desktop = Path.home() / "Desktop"
    temp_lnk = desktop / "_ptc_remote_setup_tmp.lnk"
    lnk_path = desktop / "ระบบควบคุมบอร์ดเสียงตามสาย PTC.lnk"
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{temp_lnk}'); "
        f"$sc.TargetPath = '{target_bat}'; "
        f"$sc.WorkingDirectory = '{root}'; "
        f"$sc.IconLocation = '{icon_path},0'; "
        "$sc.Save()"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    res = _run_cmd(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded], timeout=15.0)
    if temp_lnk.is_file():
        os.replace(temp_lnk, lnk_path)
    return {"ok": bool(res.get("ok")) and lnk_path.is_file(), "shortcut_path": str(lnk_path), "result": res}


def export_migration_bundle(
    base_dir: Path | str,
    output_zip_path: Path | str,
    include_audio_cache: bool = False,
) -> dict[str, Any]:
    root = Path(base_dir).resolve()
    out_zip = Path(output_zip_path)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    packed: list[str] = []

    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        env_file = root / ".env"
        if env_file.is_file():
            zf.write(env_file, ".env")
            packed.append(".env")

        db_file = root / "local_data" / "pa_schedule.db"
        if db_file.is_file():
            zf.write(db_file, "local_data/pa_schedule.db")
            packed.append("local_data/pa_schedule.db")

        if include_audio_cache:
            cache_dir = root / "local_data" / "audio_cache"
            if cache_dir.is_dir():
                for item in sorted(cache_dir.rglob("*")):
                    if item.is_file():
                        rel = item.relative_to(root).as_posix()
                        zf.write(item, rel)
                        packed.append(rel)

    return {
        "zip_path": str(out_zip),
        "files_count": len(packed),
        "files": packed,
    }


def _validate_archive_member(member_name: str, root: Path) -> Path:
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("\\"):
        raise ValueError(f"Unsafe absolute archive path: {member_name}")
    posix = PurePosixPath(normalized)
    if ".." in posix.parts or any(":" in part for part in posix.parts):
        raise ValueError(f"Unsafe traversal archive path: {member_name}")
    if normalized != ".env" and not normalized.startswith("local_data/"):
        raise ValueError(f"Disallowed archive entry: {member_name}")
    target = (root / Path(*posix.parts)).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Archive path escapes base directory: {member_name}")
    return target


def import_migration_bundle(base_dir: Path | str, zip_path: Path | str) -> dict[str, Any]:
    root = Path(base_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = [info for info in zf.infolist() if not info.is_dir()]
        targets = [(info, _validate_archive_member(info.filename, root)) for info in entries]
        for info, target in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                dst.write(src.read())
            extracted.append(info.filename.replace("\\", "/"))

    return {
        "base_dir": str(root),
        "files_count": len(extracted),
        "files": extracted,
    }


def _run_cmd(args: list[str], timeout: float = 15.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
        }


def _resolve_tailscale_exe() -> str:
    found = shutil.which("tailscale") if "shutil" in globals() else None
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
    ):
        if os.path.isfile(candidate):
            return candidate
    return "tailscale"


def install_tailscale_windows() -> dict[str, Any]:
    ps_cmd = (
        "$ErrorActionPreference='Stop'; "
        "$msi = Join-Path $env:TEMP 'tailscale-setup-latest.exe'; "
        "Invoke-WebRequest -Uri 'https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe' -OutFile $msi -UseBasicParsing; "
        "$p = Start-Process -FilePath $msi -Verb RunAs -PassThru -Wait; "
        "exit $p.ExitCode"
    )
    res = _run_cmd(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        timeout=300.0,
    )
    if res.get("ok") or os.path.isfile(r"C:\Program Files\Tailscale\tailscale.exe"):
        gui_exe = r"C:\Program Files\Tailscale\tailscale-ipn.exe"
        if os.path.isfile(gui_exe):
            try:
                subprocess.Popen([gui_exe])
            except OSError:
                pass
        res["ok"] = True
    return res


def ensure_windows_firewall_port(port: int = 8000) -> dict[str, Any]:
    rule_name = f"PTC SmartVoice Master TCP {int(port)}"
    direct = _run_cmd(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={rule_name}",
            "dir=in",
            "action=allow",
            "protocol=TCP",
            f"localport={int(port)}",
        ],
        timeout=15.0,
    )
    if direct.get("ok"):
        return direct
    arg_str = (
        f'advfirewall firewall add rule name="{rule_name}" '
        f'dir=in action=allow protocol=TCP localport={int(port)}'
    )
    ps_cmd = f"$p = Start-Process -FilePath 'netsh.exe' -ArgumentList '{arg_str}' -Verb RunAs -PassThru -Wait; exit $p.ExitCode"
    return _run_cmd(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        timeout=30.0,
    )


def probe_ssh_port(host: str, port: int = 22, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host.strip(), int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def get_tailscale_status() -> dict[str, Any]:
    ts_exe = _resolve_tailscale_exe()
    res = _run_cmd([ts_exe, "status", "--json"], timeout=8.0)
    if not res["ok"] or not res["stdout"]:
        return {
            "installed": res["returncode"] != -1,
            "online": False,
            "ip": "",
            "dns_name": "",
            "funnel_url": "",
            "error": res["stderr"],
        }
    try:
        payload = json.loads(res["stdout"])
        self_info = payload.get("Self") or {}
        ips = self_info.get("TailscaleIPs") or []
        ip_v4 = next((ip for ip in ips if "." in str(ip)), str(ips[0]) if ips else "")
        dns_name = str(self_info.get("DNSName") or "").rstrip(".")
        funnel_url = f"https://{dns_name}" if dns_name else ""
        return {
            "installed": True,
            "online": bool(self_info.get("Online", False)),
            "ip": ip_v4,
            "dns_name": dns_name,
            "funnel_url": funnel_url,
            "error": "",
        }
    except (ValueError, TypeError) as exc:
        return {
            "installed": True,
            "online": False,
            "ip": "",
            "dns_name": "",
            "funnel_url": "",
            "error": str(exc),
        }


def enable_tailscale_funnel(port: int = 8000) -> dict[str, Any]:
    return _run_cmd([_resolve_tailscale_exe(), "funnel", "--bg", str(int(port))], timeout=15.0)


def set_tailscale_hostname(hostname: str) -> dict[str, Any]:
    clean = re.sub(r"[^a-zA-Z0-9-]", "-", (hostname or "").strip().lower()).strip("-")
    if not clean:
        raise ValueError("กรุณาระบุชื่อเครื่อง เช่น ptc-phrae")
    ts_exe = _resolve_tailscale_exe()
    res = _run_cmd([ts_exe, "set", f"--hostname={clean}"], timeout=15.0)
    if res.get("ok"):
        _run_cmd([ts_exe, "funnel", "reset"], timeout=15.0)
        _run_cmd([ts_exe, "funnel", "--bg", "8000"], timeout=15.0)
    return res


def disable_tailscale_funnel() -> dict[str, Any]:
    return _run_cmd([_resolve_tailscale_exe(), "funnel", "reset"], timeout=15.0)


def register_windows_autostart(base_dir: Path | str) -> dict[str, Any]:
    root = Path(base_dir).resolve()
    start_bat = root / "setup" / "master-pc-windows" / "start_master.bat"
    return _run_cmd(
        [
            "schtasks",
            "/Create",
            "/TN",
            TASK_NAME,
            "/TR",
            f'cmd.exe /c "{start_bat}"',
            "/SC",
            "ONSTART",
            "/F",
        ],
        timeout=15.0,
    )


def remove_windows_autostart() -> dict[str, Any]:
    return _run_cmd(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=15.0)


def uninstall_master_setup(base_dir: Path | str, remove_env: bool = False) -> dict[str, Any]:
    root = Path(base_dir).resolve()
    funnel_res = disable_tailscale_funnel()
    task_res = remove_windows_autostart()
    env_removed = False
    if remove_env:
        env_path = root / ".env"
        if env_path.is_file():
            env_path.unlink()
            env_removed = True
    return {
        "funnel_disabled": funnel_res,
        "autostart_removed": task_res,
        "env_removed": env_removed,
    }


def _api_request(
    base_url: str,
    path: str,
    method: str = "GET",
    api_key: str = "",
    payload: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> Any:
    url = f"{base_url.rstrip('/')}{path}"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    body: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"ไม่สามารถเชื่อมต่อ Master Server ได้: {exc.reason}") from exc


def fetch_nodes(base_url: str = "http://127.0.0.1:8000", api_key: str = "") -> list[dict[str, Any]]:
    data = _api_request(base_url, "/api/nodes", method="GET", api_key=api_key)
    if isinstance(data, dict) and isinstance(data.get("nodes"), list):
        return data["nodes"]
    if isinstance(data, list):
        return data
    return []


def toggle_node(
    node_id: str,
    enabled: bool,
    base_url: str = "http://127.0.0.1:8000",
    api_key: str = "",
) -> dict[str, Any]:
    safe_id = urllib.parse.quote(str(node_id or "").strip(), safe="")
    return _api_request(
        base_url,
        f"/api/nodes/{safe_id}/toggle",
        method="POST",
        api_key=api_key,
        payload={"enabled": bool(enabled)},
    )


def control_node_relay(
    node_id: str,
    state: int,
    base_url: str = "http://127.0.0.1:8000",
    api_key: str = "",
) -> dict[str, Any]:
    safe_id = urllib.parse.quote(str(node_id or "").strip(), safe="")
    return _api_request(
        base_url,
        f"/api/nodes/{safe_id}/relay",
        method="POST",
        api_key=api_key,
        payload={"state": 1 if int(state) else 0},
    )


def control_node_volume(
    node_id: str,
    volume: int,
    base_url: str = "http://127.0.0.1:8000",
    api_key: str = "",
) -> dict[str, Any]:
    vol = max(0, min(100, int(volume)))
    safe_id = urllib.parse.quote(str(node_id or "").strip(), safe="")
    return _api_request(
        base_url,
        f"/api/nodes/{safe_id}/volume",
        method="POST",
        api_key=api_key,
        payload={"volume": vol},
    )


def delete_node(
    node_id: str,
    base_url: str = "http://127.0.0.1:8000",
    api_key: str = "",
) -> dict[str, Any]:
    safe_id = urllib.parse.quote(str(node_id or "").strip(), safe="")
    return _api_request(
        base_url,
        f"/api/nodes/{safe_id}",
        method="DELETE",
        api_key=api_key,
    )


def is_master_server_running(port: int = 8000) -> bool:
    global _SERVER_PROC
    if _SERVER_PROC is not None and _SERVER_PROC.poll() is None:
        return True
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
            return True
    except OSError:
        return False


def start_master_server_process(base_dir: Path | str) -> dict[str, Any]:
    global _SERVER_PROC
    if _SERVER_PROC is not None and _SERVER_PROC.poll() is None:
        return {"ok": True, "running": True, "pid": _SERVER_PROC.pid}
    root = Path(base_dir).resolve()
    _SERVER_PROC = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"],
        cwd=str(root),
    )
    return {"ok": True, "running": True, "pid": _SERVER_PROC.pid}


def stop_master_server_process() -> dict[str, Any]:
    global _SERVER_PROC
    if _SERVER_PROC is not None and _SERVER_PROC.poll() is None:
        _SERVER_PROC.terminate()
        try:
            _SERVER_PROC.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            _SERVER_PROC.kill()
        _SERVER_PROC = None
        return {"ok": True, "running": False}
    _SERVER_PROC = None
    return {"ok": True, "running": False}


def scan_lan_arp_hosts() -> list[dict[str, str]]:
    res = _run_cmd(["arp", "-a"], timeout=8.0)
    if not res["ok"] or not res["stdout"]:
        return []
    pattern = re.compile(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})\s+(\S+)")
    hosts: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in res["stdout"].splitlines():
        m = pattern.search(line)
        if not m:
            continue
        ip_str, mac_str, entry_type = m.group(1), m.group(2).lower().replace("-", ":"), m.group(3).lower()
        if ip_str in seen or ip_str.endswith(".255") or ip_str.startswith("224.") or ip_str.startswith("239."):
            continue
        if mac_str == "ff:ff:ff:ff:ff:ff":
            continue
        seen.add(ip_str)
        hosts.append({"ip": ip_str, "mac": mac_str, "type": entry_type})
    return hosts


def _open_ssh_client(host: str, username: str, password: str, port: int = 22, timeout: float = 10.0) -> Any:
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=host.strip(),
        port=int(port),
        username=(username or "root").strip(),
        password=password,
        timeout=timeout,
        allow_agent=False,
        look_for_keys=False,
    )
    setattr(client, "_ptc_sudo_password", password or "")
    return client


def _ssh_exec(client: Any, command: str, timeout: float = 60.0) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    if "sudo -S" in command:
        pw = str(getattr(client, "_ptc_sudo_password", "") or "")
        try:
            stdin.write(pw + "\n")
            stdin.flush()
        except Exception:
            pass
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    code = stdout.channel.recv_exit_status()
    return code, out, err


def ssh_inspect_child_network(
    host: str,
    username: str = "root",
    password: str = "",
    port: int = 22,
) -> dict[str, Any]:
    client = _open_ssh_client(host, username, password, port=port)
    try:
        _, hostname, _ = _ssh_exec(client, "hostname")
        _, iface_raw, _ = _ssh_exec(client, "ip -o -4 addr show | awk '{print $2, $4}'")
        _, gw_raw, _ = _ssh_exec(client, "ip route show default | awk 'NR==1{print $3, $5}'")
        interfaces: dict[str, str] = {}
        for line in iface_raw.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0] != "lo":
                interfaces[parts[0]] = parts[1]
        gw_parts = gw_raw.strip().split()
        gateway = gw_parts[0] if len(gw_parts) >= 1 else ""
        default_iface = gw_parts[1] if len(gw_parts) >= 2 else (next(iter(interfaces.keys()), "eth0"))
        return {
            "ok": True,
            "host": host.strip(),
            "hostname": hostname,
            "interfaces": interfaces,
            "gateway": gateway,
            "default_iface": default_iface,
        }
    finally:
        client.close()


def ssh_set_child_static_ip(
    host: str,
    username: str,
    password: str,
    iface: str,
    static_ip_cidr: str,
    gateway: str,
    dns: str = "8.8.8.8 1.1.1.1",
    port: int = 22,
) -> dict[str, Any]:
    host = _assert_not_protected_board(host)
    clean_iface = iface.strip()
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", clean_iface):
        raise ValueError("ชื่อ Interface ไม่ถูกต้อง")
    net_iface = ipaddress.IPv4Interface(static_ip_cidr.strip())
    gw_ip = ipaddress.IPv4Address(gateway.strip())
    dns_tokens = [str(ipaddress.IPv4Address(tok)) for tok in dns.replace(",", " ").split() if tok.strip()]
    if not dns_tokens:
        dns_tokens = ["8.8.8.8", "1.1.1.1"]

    ip_addr = str(net_iface.ip)
    netmask = str(net_iface.netmask)
    cidr = f"{ip_addr}/{net_iface.network.prefixlen}"
    dns_nm = " ".join(dns_tokens)

    q_iface = shlex.quote(clean_iface)
    q_cidr = shlex.quote(cidr)
    q_gw = shlex.quote(str(gw_ip))
    q_dns = shlex.quote(dns_nm)

    script = (
        f"if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then "
        f"CONN=$(nmcli -t -f NAME,DEVICE con show --active | awk -F: -v d={q_iface} '$2==d{{print $1; exit}}'); "
        f"if [ -n \"$CONN\" ]; then "
        f"OLD_METHOD=$(nmcli -g ipv4.method con show \"$CONN\" 2>/dev/null || echo auto); "
        f"OLD_ADDR=$(nmcli -g ipv4.addresses con show \"$CONN\" 2>/dev/null || true); "
        f"OLD_GW=$(nmcli -g ipv4.gateway con show \"$CONN\" 2>/dev/null || true); "
        f"nmcli con mod \"$CONN\" ipv4.method manual ipv4.addresses {q_cidr} ipv4.gateway {q_gw} ipv4.dns {q_dns} && "
        f"(nohup sh -c \"sleep 1; nmcli con up '$CONN'; sleep 6; "
        f"if ! ping -c 2 -W 2 {q_gw} >/dev/null 2>&1; then "
        f"if [ '$OLD_METHOD' = 'auto' ] || [ -z '$OLD_ADDR' ]; then "
        f"nmcli con mod '$CONN' ipv4.method auto ipv4.addresses '' ipv4.gateway ''; "
        f"else nmcli con mod '$CONN' ipv4.method manual ipv4.addresses '$OLD_ADDR' ipv4.gateway '$OLD_GW'; fi; "
        f"nmcli con up '$CONN'; fi\" >/dev/null 2>&1 &) && echo NMCLI_OK; "
        f"else echo NMCLI_NO_CONN; fi; "
        f"else "
        f"mkdir -p /etc/network/interfaces.d && "
        f"printf 'auto %s\\niface %s inet static\\n  address %s\\n  netmask %s\\n  gateway %s\\n  dns-nameservers %s\\n' "
        f"{q_iface} {q_iface} {shlex.quote(ip_addr)} {shlex.quote(netmask)} {q_gw} {q_dns} "
        f"> /etc/network/interfaces.d/99-ptc-static-{clean_iface} && "
        f"(nohup sh -c \"sleep 1; ifdown {q_iface} 2>/dev/null; ifup {q_iface} 2>/dev/null || ip addr replace {q_cidr} dev {q_iface}\" >/dev/null 2>&1 &) && "
        f"echo IFUPDOWN_OK; "
        f"fi"
    )

    client = _open_ssh_client(host, username, password, port=port)
    try:
        if str(username or "").strip().lower() != "root":
            run_cmd = f"printf '%s\\n' {shlex.quote(password)} | sudo -S sh -c {shlex.quote(script)}"
        else:
            run_cmd = script
        code, out, err = _ssh_exec(client, run_cmd, timeout=20.0)
        return {
            "ok": code == 0 and ("NMCLI_OK" in out or "IFUPDOWN_OK" in out),
            "new_ip": ip_addr,
            "cidr": cidr,
            "gateway": str(gw_ip),
            "iface": clean_iface,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


# A master and an old speaker board use the same folder, so look before deleting it
_REFUSE_IF_MASTER = (
    "if [ -f /opt/orangepi-pa/app/api/main.py ] || [ -f /var/lib/orangepi-pa/pa_schedule.db ]; "
    "then echo IS_MASTER; exit 3; fi; "
)
_IS_MASTER_TEXT = "บอร์ดนี้เป็นบอร์ดแม่ที่ใช้งานอยู่ จึงไม่ลบระบบให้ ถ้าต้องการพื้นที่ว่างให้ใช้หน้าพื้นที่และไฟล์"


def ssh_cleanup_child(
    host: str,
    username: str = "root",
    password: str = "",
    port: int = 22,
) -> dict[str, Any]:
    host = _assert_not_protected_board(host)
    client = _open_ssh_client(host, username, password, port=port)
    try:
        prefix = "" if (username or "root").strip() == "root" else "sudo -S "
        cmd = (
            f"{prefix}sh -c '"
            + _REFUSE_IF_MASTER +
            "systemctl stop ptc-smartvoice-child.service 2>/dev/null || true; "
            "systemctl disable ptc-smartvoice-child.service 2>/dev/null || true; "
            "pkill -9 -x aplay 2>/dev/null || true; "
            "rm -f /etc/systemd/system/ptc-smartvoice-child.service /etc/ptc-smartvoice-child.env /tmp/ptc_install_child.sh /tmp/ptc_child_agent_lite.py; "
            "rm -rf /opt/orangepi-pa; "
            "systemctl daemon-reload 2>/dev/null || true; "
            "echo CLEANUP_OK'"
        )
        code, out, err = _ssh_exec(client, cmd, timeout=45.0)
        return {
            "ok": code == 0 and "CLEANUP_OK" in out,
            "returncode": code,
            "host": host.strip(),
            "stdout": out,
            "stderr": _IS_MASTER_TEXT if "IS_MASTER" in out else err,
        }
    finally:
        client.close()


def ssh_auto_setup_child(
    base_dir: Path | str,
    host: str,
    username: str,
    password: str,
    zone_name: str,
    master_host: str,
    node_token: str,
    gpio_pin: str = "PA20",
    network_mode: str = "lan",
    ts_authkey: str = "",
    port: int = 22,
    clean_old: bool = False,
) -> dict[str, Any]:
    host = _assert_not_protected_board(host)
    root = Path(base_dir).resolve()
    local_installer = root / "setup" / "child-orangepi" / "install_child.sh"
    if not local_installer.is_file():
        local_installer = root / "scripts" / "setup_child.sh"
    if not local_installer.is_file():
        raise FileNotFoundError("ไม่พบไฟล์ install_child.sh")

    local_agent_lite = root / "app" / "services" / "child_agent_lite.py"

    client = _open_ssh_client(host, username, password, port=port)
    try:
        prefix = "" if (username or "root").strip() == "root" else "sudo -S "
        if clean_old:
            _, cleaned, _ = _ssh_exec(
                client,
                f"{prefix}sh -c '{_REFUSE_IF_MASTER}systemctl stop ptc-smartvoice-child.service 2>/dev/null || true; rm -rf /opt/orangepi-pa /etc/ptc-smartvoice-child.env'",
                timeout=30.0,
            )
            if "IS_MASTER" in cleaned:
                raise RuntimeError(_IS_MASTER_TEXT)

        sftp = client.open_sftp()
        try:
            remote_script = "/tmp/ptc_install_child.sh"
            sftp.put(str(local_installer), remote_script)
            if local_agent_lite.is_file():
                sftp.put(str(local_agent_lite), "/tmp/ptc_child_agent_lite.py")
        finally:
            sftp.close()

        mode = (network_mode or "lan").strip().lower()
        if mode not in ("lan", "tailscale", "funnel"):
            mode = "lan"
        cmd_parts = [
            "bash",
            "/tmp/ptc_install_child.sh",
            "--zone",
            shlex.quote(zone_name.strip() or "Zone 1"),
            "--master",
            shlex.quote(master_host.strip()),
            "--token",
            shlex.quote(node_token.strip()),
            "--pin",
            shlex.quote((gpio_pin or "PA20").strip()),
            "--mode",
            shlex.quote(mode),
        ]
        if ts_authkey.strip() and mode == "tailscale":
            cmd_parts.extend(["--ts-authkey", shlex.quote(ts_authkey.strip())])

        full_cmd = f"sed -i 's/\\r$//' /tmp/ptc_install_child.sh && {prefix}" + " ".join(cmd_parts)
        code, out, err = _ssh_exec(client, full_cmd, timeout=180.0)
        return {
            "ok": code == 0,
            "returncode": code,
            "host": host.strip(),
            "zone": zone_name.strip(),
            "mode": mode,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


PROTECTED_BOARD_IPS: set[str] = {"192.168.100.254"}


def _assert_not_protected_board(host: str) -> str:
    clean = (host or "").strip()
    if not clean:
        raise ValueError("กรุณาระบุ IP บอร์ดปลายทาง")
    if clean in PROTECTED_BOARD_IPS:
        raise ValueError(f"ห้ามแก้ไขบอร์ดหลักเดิม {clean} เด็ดขาด")
    return clean


def _wifi_profile_slug(ssid: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (ssid or "").strip().lower()).strip("-")
    return f"ptc-wifi-{slug or 'default'}"


def ssh_configure_wifi_always_on(
    host: str,
    username: str,
    password: str,
    ssid: str,
    wifi_password: str,
    iface: str = "wlan0",
    priority: int = 100,
    port: int = 22,
) -> dict[str, Any]:
    clean_host = _assert_not_protected_board(host)
    clean_iface = (iface or "wlan0").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", clean_iface):
        raise ValueError("ชื่อ Wi-Fi Interface ไม่ถูกต้อง")
    clean_ssid = (ssid or "").strip()
    if not clean_ssid:
        raise ValueError("กรุณาระบุชื่อ Wi-Fi (SSID)")
    clean_prio = max(0, min(999, int(priority)))
    con_name = _wifi_profile_slug(clean_ssid)

    q_iface = shlex.quote(clean_iface)
    q_ssid = shlex.quote(clean_ssid)
    q_pass = shlex.quote(wifi_password or "")
    q_con = shlex.quote(con_name)
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "

    script = (
        f"WIFI_IFACE={q_iface}; WIFI_SSID={q_ssid}; WIFI_PASS={q_pass}; WIFI_CON={q_con}; WIFI_PRIO={clean_prio}; "
        "for ap_svc in hostapd create_ap dnsmasq-ap; do "
        "systemctl disable --now \"$ap_svc\" 2>/dev/null || true; done; "
        "mkdir -p /etc/NetworkManager/conf.d && "
        "printf '[connection]\\nwifi.powersave = 2\\n' > /etc/NetworkManager/conf.d/99-ptc-wifi-powersave-off.conf && "
        "iwconfig \"$WIFI_IFACE\" power off 2>/dev/null || true; "
        "iw dev \"$WIFI_IFACE\" set power_save off 2>/dev/null || true; "
        "if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then "
        "nmcli con delete \"$WIFI_CON\" >/dev/null 2>&1 || true; "
        "if [ -n \"$WIFI_PASS\" ]; then "
        "nmcli con add type wifi ifname \"$WIFI_IFACE\" con-name \"$WIFI_CON\" ssid \"$WIFI_SSID\" "
        "802-11-wireless.mode infrastructure wifi-sec.key-mgmt wpa-psk wifi-sec.psk \"$WIFI_PASS\" "
        "connection.autoconnect yes connection.autoconnect-priority \"$WIFI_PRIO\" connection.autoconnect-retries 0 802-11-wireless.powersave 2 >/dev/null; "
        "else "
        "nmcli con add type wifi ifname \"$WIFI_IFACE\" con-name \"$WIFI_CON\" ssid \"$WIFI_SSID\" "
        "802-11-wireless.mode infrastructure connection.autoconnect yes connection.autoconnect-priority \"$WIFI_PRIO\" connection.autoconnect-retries 0 802-11-wireless.powersave 2 >/dev/null; "
        "fi; "
        "systemctl reload NetworkManager 2>/dev/null || true; "
        "nmcli con up \"$WIFI_CON\" >/dev/null 2>&1 || nmcli dev connect \"$WIFI_IFACE\" >/dev/null 2>&1 || true; "
        "else "
        "mkdir -p /etc/wpa_supplicant /etc/network/interfaces.d && "
        "if [ ! -f /etc/wpa_supplicant/wpa_supplicant.conf ]; then "
        "  printf 'ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev\\nupdate_config=1\\ncountry=TH\\n' > /etc/wpa_supplicant/wpa_supplicant.conf; "
        "fi && "
        "printf '\\nnetwork={\\n    ssid=\"%s\"\\n    psk=\"%s\"\\n    scan_ssid=1\\n    priority=%s\\n}\\n' \"$WIFI_SSID\" \"$WIFI_PASS\" \"$WIFI_PRIO\" >> /etc/wpa_supplicant/wpa_supplicant.conf && "
        "chmod 600 /etc/wpa_supplicant/wpa_supplicant.conf && "
        "printf 'allow-hotplug %s\\nauto %s\\niface %s inet dhcp\\n    wpa-conf /etc/wpa_supplicant/wpa_supplicant.conf\\n    wireless-power off\\n' \"$WIFI_IFACE\" \"$WIFI_IFACE\" \"$WIFI_IFACE\" > /etc/network/interfaces.d/99-ptc-wifi; "
        "fi && "
        "cat >/usr/local/bin/ptc-wifi-watchdog.sh <<'WDEOF'\n"
        "#!/usr/bin/env bash\n"
        f"IFACE={q_iface}\n"
        "iwconfig \"$IFACE\" power off 2>/dev/null || true\n"
        "iw dev \"$IFACE\" set power_save off 2>/dev/null || true\n"
        "GW=\"$(ip route show default dev \"$IFACE\" 2>/dev/null | awk 'NR==1{print $3}')\"\n"
        "if [[ -n \"$GW\" ]] && ping -c 1 -W 2 \"$GW\" >/dev/null 2>&1; then exit 0; fi\n"
        "if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then\n"
        "  nmcli radio wifi on 2>/dev/null || true\n"
        "  nmcli dev set \"$IFACE\" autoconnect yes 2>/dev/null || true\n"
        "  nmcli dev connect \"$IFACE\" 2>/dev/null || true\n"
        "else\n"
        "  wpa_cli -i \"$IFACE\" reconnect 2>/dev/null || true\n"
        "fi\n"
        "WDEOF\n"
        "chmod +x /usr/local/bin/ptc-wifi-watchdog.sh && "
        "cat >/etc/systemd/system/ptc-wifi-watchdog.service <<'SVCEOF'\n"
        "[Unit]\nDescription=PTC SmartVoice Always-On Wi-Fi Watchdog\nAfter=network.target\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/local/bin/ptc-wifi-watchdog.sh\nSVCEOF\n"
        "cat >/etc/systemd/system/ptc-wifi-watchdog.timer <<'TMREOF'\n"
        "[Unit]\nDescription=Run PTC SmartVoice Wi-Fi Watchdog every 30s\n\n"
        "[Timer]\nOnBootSec=30s\nOnUnitActiveSec=30s\nAccuracySec=5s\n\n"
        "[Install]\nWantedBy=timers.target\nTMREOF\n"
        "systemctl daemon-reload && systemctl enable --now ptc-wifi-watchdog.timer && echo WIFI_ALWAYS_ON_OK"
    )

    full_cmd = f"{prefix}bash -c {shlex.quote(script)}" if prefix else script
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, full_cmd, timeout=45.0)
        return {
            "ok": code == 0 and "WIFI_ALWAYS_ON_OK" in out,
            "returncode": code,
            "host": clean_host,
            "iface": clean_iface,
            "ssid": clean_ssid,
            "con_name": con_name,
            "priority": clean_prio,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_list_saved_wifi(
    host: str,
    username: str,
    password: str,
    port: int = 22,
) -> dict[str, Any]:
    """List saved Wi-Fi connections and active SSID on Orange Pi Master without exposing passwords."""
    clean_host = _assert_not_protected_board(host)
    script = (
        "echo ACTIVE_SSID=$(nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | awk -F: '$1==\"yes\"{print $2; exit}'); "
        "nmcli -t -f NAME,TYPE,AUTOCONNECT,AUTOCONNECT-PRIORITY,DEVICE con show 2>/dev/null | sed 's/^/CON=/'"
    )
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, script, timeout=20.0)
        active_ssid = ""
        profiles: list[dict[str, Any]] = []
        for ln in out.splitlines():
            if ln.startswith("ACTIVE_SSID="):
                active_ssid = ln.split("=", 1)[1].strip()
            elif ln.startswith("CON="):
                parts = ln[4:].split(":")
                if len(parts) >= 5 and parts[1] == "802-11-wireless":
                    try:
                        prio = int(parts[3] or 0)
                    except ValueError:
                        prio = 0
                    dev = parts[4].strip()
                    profiles.append(
                        {
                            "name": parts[0].strip(),
                            "autoconnect": parts[2].strip().lower() == "yes",
                            "priority": prio,
                            "active": bool(dev and dev != "--"),
                            "device": dev if dev != "--" else "",
                        }
                    )
        profiles.sort(key=lambda x: (not x["active"], -x["priority"], x["name"].lower()))
        return {
            "ok": code == 0,
            "host": clean_host,
            "active_ssid": active_ssid,
            "profiles": profiles,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_delete_saved_wifi(
    host: str,
    username: str,
    password: str,
    con_name: str,
    port: int = 22,
) -> dict[str, Any]:
    """Delete a saved NetworkManager Wi-Fi profile on Orange Pi Master safely."""
    clean_host = _assert_not_protected_board(host)
    clean_name = (con_name or "").strip()
    if not clean_name:
        raise ValueError("กรุณาระบุชื่อโปรไฟล์ Wi-Fi ที่ต้องการลบ")
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    script = f"nmcli con delete {shlex.quote(clean_name)} && echo WIFI_DELETED"
    full_cmd = f"{prefix}bash -c {shlex.quote(script)}" if prefix else script
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, full_cmd, timeout=20.0)
        return {
            "ok": code == 0 and "WIFI_DELETED" in out,
            "host": clean_host,
            "con_name": clean_name,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def _build_master_lite_code_zip(root: Path, out_zip: Path) -> Path:
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_dir in ("app", "static"):
            src_dir = root / rel_dir
            if src_dir.is_dir():
                for item in sorted(src_dir.rglob("*")):
                    if not item.is_file():
                        continue
                    if "__pycache__" in item.parts or item.suffix == ".pyc":
                        continue
                    zf.write(item, item.relative_to(root).as_posix())
        for req_name in ("requirements-master-lite.txt", "requirements.txt"):
            req_file = root / req_name
            if req_file.is_file():
                zf.write(req_file, req_name)
    return out_zip


def ssh_setup_master_orangepi_lite(
    base_dir: Path | str,
    host: str,
    username: str,
    password: str,
    node_token: str,
    wifi_ssid: str = "",
    wifi_password: str = "",
    ts_authkey: str = "",
    ts_hostname: str = "ptc-master",
    port: int = 22,
) -> dict[str, Any]:
    clean_host = _assert_not_protected_board(host)
    clean_token = (node_token or "").strip()
    if not clean_token:
        raise ValueError("กรุณาระบุ NODE_TOKEN ก่อนติดตั้งเครื่องแม่")

    root = Path(base_dir).resolve()
    local_installer = root / "setup" / "master-orangepi-lite" / "install_master_lite.sh"
    if not local_installer.is_file():
        raise FileNotFoundError("ไม่พบไฟล์ setup/master-orangepi-lite/install_master_lite.sh")

    import tempfile

    with tempfile.TemporaryDirectory() as tmp_dir:
        bundle_zip = _build_master_lite_code_zip(root, Path(tmp_dir) / "ptc_master_lite.zip")
        client = _open_ssh_client(clean_host, username, password, port=port)
        try:
            prefix = "" if (username or "root").strip() == "root" else "sudo -S "
            sftp = client.open_sftp()
            try:
                sftp.put(str(local_installer), "/tmp/ptc_install_master_lite.sh")
                sftp.put(str(bundle_zip), "/tmp/ptc_master_lite.zip")
            finally:
                sftp.close()

            cmd_parts = [
                "bash",
                "/tmp/ptc_install_master_lite.sh",
                "--token",
                shlex.quote(clean_token),
                "--ts-hostname",
                shlex.quote((ts_hostname or "ptc-master").strip()),
            ]
            if wifi_ssid.strip():
                cmd_parts.extend(["--wifi-ssid", shlex.quote(wifi_ssid.strip())])
                cmd_parts.extend(["--wifi-pass", shlex.quote(wifi_password or "")])
            if ts_authkey.strip():
                cmd_parts.extend(["--ts-authkey", shlex.quote(ts_authkey.strip())])

            unpack_cmd = (
                "mkdir -p /opt/orangepi-pa && "
                "python3 -c \"import zipfile; zipfile.ZipFile('/tmp/ptc_master_lite.zip').extractall('/opt/orangepi-pa')\" && "
                "sed -i 's/\\r$//' /tmp/ptc_install_master_lite.sh"
            )
            full_cmd = f"{prefix}sh -c {shlex.quote(unpack_cmd + ' && ' + ' '.join(cmd_parts))}" if prefix else (
                f"{unpack_cmd} && {' '.join(cmd_parts)}"
            )
            code, out, err = _ssh_exec(client, full_cmd, timeout=1800.0)
            funnel_url = ""
            for line in out.splitlines():
                if line.strip().startswith("FUNNEL_URL="):
                    funnel_url = line.strip().split("=", 1)[1].strip()
                    break
            ok = code == 0 and "MASTER_LITE_OK" in out
            result = {"ok": ok, "returncode": code, "host": clean_host, "funnel_url": funnel_url, "stdout": out, "stderr": err}
            if ok:
                # The installer makes up the password, so the user must learn where it is
                result["notice"] = (
                    f"ติดตั้งแล้ว เปิด http://{clean_host}:8000 ชื่อผู้ใช้ admin ดูรหัสผ่านครั้งแรกโดยเปิด PowerShell พิมพ์ "
                    f"ssh root@{clean_host} grep ADMIN_PASSWORD= /opt/orangepi-pa/.env"
                )
            elif problem := _login_problem(out, err):
                result["error"] = problem
            return result
        finally:
            client.close()


def _login_problem(out: str, err: str) -> str:
    """A new system often lets nobody work before the first password is changed."""
    if re.search(r"password change required|required to change your password|password has expired", f"{out} {err}", re.I):
        return "Pi บังคับให้เปลี่ยนรหัสครั้งแรกก่อน เปิด PowerShell พิมพ์ ssh root@IPของPi แล้วตั้งรหัสใหม่ตามที่ถาม จากนั้นใส่รหัสใหม่ในโปรแกรม"
    return ""


def check_board_backup(path: Path | str) -> str:
    """Why this .zip cannot bring a board back, or "" when it can."""
    import sqlite3
    import tempfile

    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if ".env" not in names or "pa_schedule.db" not in names:
                return "ไม่มีตารางประกาศหรือค่าตั้งของบอร์ดแม่อยู่ข้างใน"
            if zf.testzip():
                return "ไฟล์เสียหาย"
            with tempfile.TemporaryDirectory() as folder:
                database = sqlite3.connect(zf.extract("pa_schedule.db", folder))
                try:
                    tables = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    healthy = database.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                finally:
                    database.close()
    except (OSError, zipfile.BadZipFile, sqlite3.DatabaseError):
        return "ไฟล์เสียหาย"
    return "" if healthy and "schedules" in tables else "ฐานข้อมูลในไฟล์ใช้ไม่ได้"


def ssh_backup_master_bundle(
    host: str,
    username: str,
    password: str,
    output_zip_path: Path | str,
    app_dir: str = "/opt/orangepi-pa",
    data_dir: str = "/var/lib/orangepi-pa",
    port: int = 22,
) -> dict[str, Any]:
    """WAL-safe backup of Linux Master (.env, pa_schedule.db via sqlite3 .backup, audio_presets/)."""
    clean_host = _assert_not_protected_board(host)
    out_path = Path(output_zip_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    q_app = shlex.quote(app_dir.rstrip("/"))
    q_data = shlex.quote(data_dir.rstrip("/"))
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    remote_zip = "/tmp/ptc_master_backup.zip"

    backup_script = (
        "set -e; umask 077; "  # the file holds passwords and /tmp is open to every user
        f"APP_DIR={q_app}; DATA_DIR={q_data}; rm -f {shlex.quote(remote_zip)}; "
        "STAGE=$(mktemp -d /tmp/ptc_bk_XXXXXX); "
        "trap 'rm -rf \"$STAGE\"' EXIT; "
        "if [ -f \"$APP_DIR/.env\" ]; then cp -a \"$APP_DIR/.env\" \"$STAGE/.env\"; fi; "
        "if [ -f \"$DATA_DIR/pa_schedule.db\" ]; then "
        "  if command -v sqlite3 >/dev/null 2>&1; then "
        "    sqlite3 \"$DATA_DIR/pa_schedule.db\" \".backup '$STAGE/pa_schedule.db'\"; "
        "  else "
        "    python3 -c \"import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()\" \"$DATA_DIR/pa_schedule.db\" \"$STAGE/pa_schedule.db\"; "
        "  fi; "
        "fi; "
        "if [ -d \"$APP_DIR/audio_presets\" ]; then cp -a \"$APP_DIR/audio_presets\" \"$STAGE/audio_presets\"; fi; "
        f"python3 -c \"import os,zipfile,sys; root=sys.argv[1]; zf=zipfile.ZipFile(sys.argv[2],'w',zipfile.ZIP_DEFLATED); "
        "[zf.write(os.path.join(dp,fn), os.path.relpath(os.path.join(dp,fn), root)) for dp,_,fns in os.walk(root) for fn in fns]; zf.close()\" "
        f"\"$STAGE\" {shlex.quote(remote_zip)}; "
        f"if [ -n \"${{SUDO_USER:-}}\" ]; then chown \"$SUDO_USER\" {shlex.quote(remote_zip)}; fi; echo BACKUP_OK"
    )
    full_cmd = f"{prefix}bash -c {shlex.quote(backup_script)}" if prefix else backup_script

    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, full_cmd, timeout=90.0)
        if code != 0 or "BACKUP_OK" not in out:
            return {"ok": False, "returncode": code, "host": clean_host, "stdout": out, "stderr": err, "error": _login_problem(out, err) or "สำรองไม่สำเร็จ ยังไม่มีไฟล์สำรองใหม่"}
        # A half-copied file must not replace an older good backup of the same name
        part = out_path.with_name(out_path.name + ".part")
        sftp = client.open_sftp()
        try:
            sftp.get(remote_zip, str(part))
        finally:
            sftp.close()
        _ssh_exec(client, f"rm -f {shlex.quote(remote_zip)}", timeout=15.0)
        problem = check_board_backup(part)
        if problem:
            part.unlink(missing_ok=True)
            return {"ok": False, "host": clean_host, "stdout": out, "stderr": err, "error": f"ไฟล์สำรองใช้ไม่ได้: {problem} ลองสำรองใหม่"}
        part.replace(out_path)
        return {
            "ok": True,
            "host": clean_host,
            "output_zip": str(out_path),
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_restore_master_bundle(
    host: str,
    username: str,
    password: str,
    input_zip_path: Path | str,
    app_dir: str = "/opt/orangepi-pa",
    data_dir: str = "/var/lib/orangepi-pa",
    port: int = 22,
) -> dict[str, Any]:
    """Restore Linux Master bundle (.env, pa_schedule.db, audio_presets/) safely with service stop/start."""
    clean_host = _assert_not_protected_board(host)
    in_path = Path(input_zip_path)
    if not in_path.is_file():
        raise FileNotFoundError(f"ไม่พบไฟล์ Backup: {in_path}")

    # Validate zip members locally against path traversal before uploading
    with zipfile.ZipFile(in_path, "r") as zf:
        for name in zf.namelist():
            norm = PurePosixPath(name.replace("\\", "/"))
            if norm.is_absolute() or ".." in norm.parts:
                raise ValueError(f"พบพาธไม่ปลอดภัยในไฟล์ Backup: {name}")

    problem = check_board_backup(in_path)
    if problem:
        raise ValueError(f"ใช้ไฟล์นี้กู้คืนไม่ได้: {problem} ยังไม่ได้เปลี่ยนอะไรบน Pi")

    # Stops ptc-smartvoice-master.service, clears pa_schedule.db-wal, and puts the old data back when the system does not start
    script = (Path(__file__).resolve().parents[1] / "setup" / "move-board" / "restore.sh").read_text(encoding="utf-8")
    remote_zip = f"/tmp/ptc_master_restore_{os.urandom(6).hex()}.zip"
    values = f"APP_DIR={shlex.quote(app_dir.rstrip('/'))}\nDATA_DIR={shlex.quote(data_dir.rstrip('/'))}\nZIP={remote_zip}\n"
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    full_cmd = f"{prefix}bash -c {shlex.quote(values + script)}"

    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        sftp = client.open_sftp()
        try:
            sftp.put(str(in_path), remote_zip)
            sftp.chmod(remote_zip, 0o600)
        finally:
            sftp.close()
        code, out, err = _ssh_exec(client, full_cmd, timeout=300.0)
        ok = code == 0 and "RESTORE_OK" in out
        result = {"ok": ok, "returncode": code, "host": clean_host, "stdout": out, "stderr": err}
        if ok:
            result["notice"] = "กู้คืนแล้ว รหัสเข้าเว็บกลับเป็นรหัสของบอร์ดเดิม ไม่ใช่รหัสที่ตั้งตอนติดตั้งบอร์ดนี้"
        elif "NOT_INSTALLED" in out:
            result["error"] = "Pi เครื่องนี้ยังไม่มีระบบเครื่องแม่ ติดตั้งก่อนด้วยปุ่มติดตั้งระบบบอร์ดแม่ แล้วค่อยกู้คืน ยังไม่ได้เปลี่ยนอะไร"
        elif "RESTORE_UNDONE" in out:
            result["error"] = "เปิดระบบด้วยข้อมูลในไฟล์สำรองไม่ได้ จึงใส่ข้อมูลเดิมของ Pi กลับให้แล้ว"
        else:
            result["error"] = _login_problem(out, err) or "กู้คืนไม่สำเร็จ กดตรวจ 10 จุดเพื่อดูว่า Pi ติดตรงไหน"
        return result
    finally:
        client.close()


def ssh_check_master_health(
    host: str,
    username: str,
    password: str,
    port: int = 22,
) -> dict[str, Any]:
    clean_host = _assert_not_protected_board(host)
    script = (
        "PYBIN=$(command -v /opt/python311/bin/python3 || command -v python3); "
        "echo SVC_MASTER=$(systemctl is-active ptc-smartvoice-master.service 2>/dev/null || echo inactive); "
        "echo SVC_TAILSCALE=$(systemctl is-active tailscaled.service 2>/dev/null || echo inactive); "
        "echo SVC_WATCHDOG=$(systemctl is-active ptc-wifi-watchdog.timer 2>/dev/null || echo inactive); "
        "echo SVC_ZRAM=$(systemctl is-active ptc-zram.service 2>/dev/null || echo inactive); "
        "echo RAM_AVAIL_MB=$(free -m | awk '/^Mem:/{print $7}'); "
        "echo ZRAM_FREE_MB=$(free -m | awk '/^Swap:/{print $4}'); "
        "if curl -fsS --max-time 3 http://127.0.0.1:8000/api/health >/dev/null 2>&1; then echo HEALTH_OK=1; else echo HEALTH_OK=0; fi; "
        "TS_DNS=$(tailscale status --json 2>/dev/null | \"$PYBIN\" -c 'import json,sys; d=json.load(sys.stdin); print((d.get(\"Self\") or {}).get(\"DNSName\",\"\").rstrip(\".\"))' 2>/dev/null || true); "
        "echo TS_DNS=$TS_DNS; "
        "FUNNEL_STAT=$(tailscale funnel status 2>/dev/null || true); "
        "if printf '%s' \"$FUNNEL_STAT\" | grep -qi 'Funnel on' && printf '%s' \"$FUNNEL_STAT\" | grep -q '8000'; then "
        "  echo FUNNEL_ACTIVE=1; "
        "  if [ -n \"$TS_DNS\" ]; then echo FUNNEL_URL=https://$TS_DNS; else echo FUNNEL_URL=; fi; "
        "else "
        "  echo FUNNEL_ACTIVE=0; echo FUNNEL_URL=; "
        "fi"
    )
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, script, timeout=20.0)
        kv: dict[str, str] = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        services = {
            "master": kv.get("SVC_MASTER", "unknown"),
            "tailscaled": kv.get("SVC_TAILSCALE", "unknown"),
            "wifi_watchdog": kv.get("SVC_WATCHDOG", "unknown"),
            "zram": kv.get("SVC_ZRAM", "unknown"),
        }
        health_ok = kv.get("HEALTH_OK") == "1"
        raw_funnel_url = kv.get("FUNNEL_URL", "")
        if "FUNNEL_ACTIVE" in kv:
            funnel_active = kv.get("FUNNEL_ACTIVE") == "1"
            eff_funnel_url = raw_funnel_url if funnel_active else ""
        else:
            funnel_active = bool(raw_funnel_url)
            eff_funnel_url = raw_funnel_url
        return {
            "ok": code == 0 and health_ok and services["master"] == "active",
            "host": clean_host,
            "services": services,
            "ram_avail_mb": kv.get("RAM_AVAIL_MB", "?"),
            "zram_free_mb": kv.get("ZRAM_FREE_MB", "?"),
            "health_ok": health_ok,
            "tailscale_dns": kv.get("TS_DNS", ""),
            "funnel_active": funnel_active,
            "funnel_url": eff_funnel_url,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_enable_tailscale_funnel(
    host: str,
    username: str,
    password: str,
    hostname: str = "ptc-master",
    ts_authkey: str = "",
    port: int = 22,
) -> dict[str, Any]:
    clean_host = _assert_not_protected_board(host)
    clean_name = re.sub(r"[^a-zA-Z0-9-]", "-", (hostname or "ptc-master").strip()).strip("-") or "ptc-master"
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    if ts_authkey.strip():
        up_cmd = f"tailscale up --authkey={shlex.quote(ts_authkey.strip())} --hostname={shlex.quote(clean_name)} 2>&1 || true"
    else:
        up_cmd = f"timeout 8 tailscale up --hostname={shlex.quote(clean_name)} 2>&1 || true"

    script = (
        "PYBIN=$(command -v /opt/python311/bin/python3 || command -v python3); "
        "systemctl enable --now tailscaled.service 2>/dev/null || true; "
        f"UP_OUT=$({up_cmd}); "
        "AUTH_URL=$(printf '%s\\n' \"$UP_OUT\" | grep -oE 'https://login\\.tailscale\\.com/a/[^[:space:]]+' | head -n 1 || true); "
        "if [ -z \"$AUTH_URL\" ]; then AUTH_URL=$(printf '%s\\n' \"$UP_OUT\" | grep -oE 'https://login\\.tailscale\\.com/[^[:space:]]+' | head -n 1 || true); fi; "
        "echo AUTH_URL=$AUTH_URL; "
        "if command -v script >/dev/null 2>&1; then "
        "  FUN_OUT=$(script -q -c 'timeout 8 tailscale funnel --bg 8000' /dev/null 2>&1 || true); "
        "else "
        "  FUN_OUT=$(timeout 8 tailscale funnel --bg 8000 </dev/null 2>&1 || true); "
        "fi; "
        "FUNNEL_ENABLE_URL=$(printf '%s\\n' \"$FUN_OUT\" | tr -d '\\r' | grep -oE 'https://login\\.tailscale\\.com/f/[^[:space:]]+' | head -n 1 || true); "
        "echo FUNNEL_ENABLE_URL=$FUNNEL_ENABLE_URL; "
        "TS_DNS=$(tailscale status --json 2>/dev/null | \"$PYBIN\" -c 'import json,sys; d=json.load(sys.stdin); print((d.get(\"Self\") or {}).get(\"DNSName\",\"\").rstrip(\".\"))' 2>/dev/null || true); "
        "echo TS_DNS=$TS_DNS; "
        "FUNNEL_STAT=$(tailscale funnel status 2>/dev/null || true); "
        "if printf '%s' \"$FUNNEL_STAT\" | grep -qi 'Funnel on' && printf '%s' \"$FUNNEL_STAT\" | grep -q '8000'; then "
        "  echo FUNNEL_ACTIVE=1; "
        "  if [ -n \"$TS_DNS\" ]; then echo FUNNEL_URL=https://$TS_DNS; else echo FUNNEL_URL=; fi; "
        "else "
        "  echo FUNNEL_ACTIVE=0; echo FUNNEL_URL=; "
        "fi"
    )
    full_cmd = f"{prefix}bash -c {shlex.quote(script)}" if prefix else script
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, full_cmd, timeout=45.0)
        auth_url = ""
        funnel_enable_url = ""
        funnel_url = ""
        ts_dns = ""
        funnel_active: bool | None = None
        for line in out.splitlines():
            if line.startswith("AUTH_URL="):
                auth_url = line.split("=", 1)[1].strip()
            elif line.startswith("FUNNEL_ENABLE_URL="):
                funnel_enable_url = line.split("=", 1)[1].strip()
            elif line.startswith("FUNNEL_URL="):
                funnel_url = line.split("=", 1)[1].strip()
            elif line.startswith("TS_DNS="):
                ts_dns = line.split("=", 1)[1].strip()
            elif line.startswith("FUNNEL_ACTIVE="):
                funnel_active = line.split("=", 1)[1].strip() == "1"
        if funnel_active is None:
            funnel_active = bool(funnel_url)
        if not funnel_active:
            funnel_url = ""
        return {
            "ok": code == 0 and bool(funnel_url or auth_url or funnel_enable_url),
            "host": clean_host,
            "auth_url": auth_url,
            "funnel_enable_url": funnel_enable_url,
            "funnel_active": funnel_active,
            "tailscale_dns": ts_dns,
            "funnel_url": funnel_url,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_reboot_board(
    host: str,
    username: str,
    password: str,
    port: int = 22,
) -> dict[str, Any]:
    clean_host = _assert_not_protected_board(host)
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    cmd = f"{prefix}sh -c '(sleep 1; reboot) >/dev/null 2>&1 &' && echo REBOOT_SCHEDULED"
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, cmd, timeout=15.0)
        return {
            "ok": code == 0 and "REBOOT_SCHEDULED" in out,
            "host": clean_host,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_install_tailscale(
    host: str,
    username: str,
    password: str,
    port: int = 22,
) -> dict[str, Any]:
    """Install Tailscale on Orange Pi (official script with ARMv7 static tarball fallback for Debian 9)."""
    clean_host = _assert_not_protected_board(host)
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    script = (
        "set -e; "
        "if command -v tailscale >/dev/null 2>&1; then "
        "  echo ALREADY_INSTALLED=1; tailscale version | head -n 1; "
        "  systemctl enable --now tailscaled.service 2>/dev/null || true; exit 0; "
        "fi; "
        # Without the file check, a failed download gives an empty script, which counts as a success
        "if curl -fsSL https://tailscale.com/install.sh -o /tmp/ts_install.sh && sh /tmp/ts_install.sh 2>&1 && command -v tailscale >/dev/null; then "
        "  echo METHOD=official; "
        "else "
        "  echo METHOD=static_arm; "
        "  ARCH=$(uname -m); "
        "  TS_ARCH=arm; [ \"$ARCH\" = \"aarch64\" ] && TS_ARCH=arm64; "
        "  TGZ=$(curl -fsSL https://pkgs.tailscale.com/stable/ | grep -oE \"tailscale_[0-9.]+_${TS_ARCH}\\.tgz\" | head -n 1); "
        "  curl -fsSL \"https://pkgs.tailscale.com/stable/$TGZ\" -o /tmp/ts.tgz; "
        "  tar -xzf /tmp/ts.tgz -C /tmp; "
        "  cp /tmp/tailscale_*/tailscale /usr/local/bin/tailscale; "
        "  cp /tmp/tailscale_*/tailscaled /usr/local/bin/tailscaled; "
        "  chmod +x /usr/local/bin/tailscale /usr/local/bin/tailscaled; "
        "  rm -rf /tmp/ts.tgz /tmp/tailscale_*; "
        "  if [ ! -f /etc/systemd/system/tailscaled.service ]; then "
        "    printf '[Unit]\\nDescription=Tailscale node agent\\nAfter=network-online.target\\n[Service]\\nExecStart=/usr/local/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock\\nRestart=on-failure\\n[Install]\\nWantedBy=multi-user.target\\n' > /etc/systemd/system/tailscaled.service; "
        "    mkdir -p /var/lib/tailscale /run/tailscale; "
        "    systemctl daemon-reload; "
        "  fi; "
        "fi; "
        "command -v tailscale >/dev/null 2>&1 || { echo TS_MISSING; exit 1; }; "
        "systemctl enable --now tailscaled.service 2>/dev/null || true; "
        "echo INSTALLED_VERSION=$(tailscale version 2>/dev/null | head -n 1 || echo unknown)"
    )
    full_cmd = f"{prefix}bash -c {shlex.quote(script)}" if prefix else script
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        code, out, err = _ssh_exec(client, full_cmd, timeout=420.0)
        return {
            "ok": code == 0,
            "error": "" if code == 0 else _login_problem(out, err) or "ติดตั้ง Tailscale ไม่สำเร็จ ตรวจว่า Pi ออกอินเทอร์เน็ตได้และนาฬิกาตรง แล้วลองใหม่",
            "host": clean_host,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_poll_tailscale_and_funnel(
    host: str,
    username: str,
    password: str,
    hostname: str = "ptc-master",
    wait_seconds: int = 90,
    port: int = 22,
) -> dict[str, Any]:
    """Poll Tailscale on Orange Pi until OAuth login finishes, then enable Funnel on port 8000."""
    clean_host = _assert_not_protected_board(host)
    clean_name = re.sub(r"[^a-zA-Z0-9-]", "-", (hostname or "ptc-master").strip()).strip("-") or "ptc-master"
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    deadline = time.time() + max(5, min(180, int(wait_seconds)))
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        state = "Unknown"
        funnel_url = ""
        funnel_enable_url = ""
        while time.time() < deadline:
            check_script = (
                "PYBIN=$(command -v /opt/python311/bin/python3 || command -v python3); "
                "tailscale status --json 2>/dev/null | \"$PYBIN\" -c "
                "'import json,sys; d=json.load(sys.stdin); "
                "print(\"STATE=\" + str(d.get(\"BackendState\",\"\"))); "
                "print(\"DNS=\" + str((d.get(\"Self\") or {}).get(\"DNSName\",\"\")).rstrip(\".\"))' 2>/dev/null || echo STATE=ERR"
            )
            _, out, _ = _ssh_exec(client, check_script, timeout=10.0)
            dns_name = ""
            for ln in out.splitlines():
                if ln.startswith("STATE="):
                    state = ln.split("=", 1)[1].strip()
                elif ln.startswith("DNS="):
                    dns_name = ln.split("=", 1)[1].strip()
            if state == "Running" and dns_name:
                fun_cmd = (
                    f"tailscale set --hostname={shlex.quote(clean_name)} 2>/dev/null || true; "
                    "if command -v script >/dev/null 2>&1; then "
                    "  FUN_OUT=$(script -q -c 'timeout 6 tailscale funnel --bg 8000' /dev/null 2>&1 || true); "
                    "else "
                    "  FUN_OUT=$(timeout 6 tailscale funnel --bg 8000 </dev/null 2>&1 || true); "
                    "fi; "
                    "FUNNEL_ENABLE_URL=$(printf '%s\\n' \"$FUN_OUT\" | tr -d '\\r' | grep -oE 'https://login\\.tailscale\\.com/f/[^[:space:]]+' | head -n 1 || true); "
                    "echo FUNNEL_ENABLE_URL=$FUNNEL_ENABLE_URL; "
                    "FUNNEL_STAT=$(tailscale funnel status 2>/dev/null || true); "
                    "if printf '%s' \"$FUNNEL_STAT\" | grep -qi 'Funnel on' && printf '%s' \"$FUNNEL_STAT\" | grep -q '8000'; then "
                    "  echo FUNNEL_ACTIVE=1; "
                    "else echo FUNNEL_ACTIVE=0; fi"
                )
                full_fun = f"{prefix}bash -c {shlex.quote(fun_cmd)}" if prefix else fun_cmd
                _, f_out, _ = _ssh_exec(client, full_fun, timeout=20.0)
                f_active = False
                for fln in f_out.splitlines():
                    if fln.startswith("FUNNEL_ENABLE_URL=") and fln.split("=", 1)[1].strip():
                        funnel_enable_url = fln.split("=", 1)[1].strip()
                    elif fln.startswith("FUNNEL_ACTIVE="):
                        f_active = fln.split("=", 1)[1].strip() == "1"
                if f_active:
                    funnel_url = f"https://{dns_name}"
                    return {
                        "ok": True,
                        "host": clean_host,
                        "state": state,
                        "funnel_active": True,
                        "funnel_url": funnel_url,
                        "funnel_enable_url": "",
                    }
            time.sleep(2.5)
        err_msg = (
            "ยังไม่ได้กดเปิดอนุญาต Funnel ในบัญชี Tailscale (กรุณาเปิดลิงก์อนุมัติ Funnel แล้วกด Enable)"
            if funnel_enable_url
            else "หมดเวลารอล็อกอินหรือเปิดลิงก์ Tailscale Funnel"
        )
        return {
            "ok": False,
            "host": clean_host,
            "state": state,
            "funnel_active": False,
            "funnel_url": "",
            "funnel_enable_url": funnel_enable_url,
            "error": err_msg,
        }
    finally:
        client.close()


def ssh_diagnose_and_heal(
    host: str,
    username: str,
    password: str,
    auto_heal: bool = False,
    port: int = 22,
) -> dict[str, Any]:
    """Run 10-point Orange Pi Master diagnostics and optionally apply safe Auto-Heal playbooks."""
    clean_host = _assert_not_protected_board(host)
    prefix = "" if (username or "root").strip() == "root" else "sudo -S "
    diag_script = r"""
PYBIN=$(command -v /opt/python311/bin/python3 || command -v python3)
echo "SVC_MASTER=$(systemctl is-active ptc-smartvoice-master.service 2>/dev/null || echo inactive)"
echo "SVC_TS=$(systemctl is-active tailscaled.service 2>/dev/null || echo inactive)"
echo "SVC_WIFI=$(systemctl is-active ptc-wifi-watchdog.timer 2>/dev/null || echo inactive)"
echo "SVC_ZRAM=$(systemctl is-active ptc-zram.service 2>/dev/null || echo inactive)"
echo "HEALTH_HTTP=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8000/api/health 2>/dev/null || echo 000)"
echo "RAM_AVAIL_MB=$(free -m | awk '/^Mem:/ {print $7}')"
echo "DISK_USED_PCT=$(df / | awk 'NR==2 {gsub("%","",$5); print $5}')"
echo "DISK_FREE_GB=$(df -h / | awk 'NR==2 {print $4}')"
echo "TZ=$(cat /etc/timezone 2>/dev/null || date +%Z)"
echo "GW_OK=$(GW=$(ip route | awk '/default/ {print $3; exit}'); [ -n "$GW" ] && ping -c 1 -W 1 "$GW" >/dev/null 2>&1 && echo 1 || echo 0)"
echo "TS_STATE=$(tailscale status --json 2>/dev/null | "$PYBIN" -c 'import json,sys; print(json.load(sys.stdin).get("BackendState",""))' 2>/dev/null || echo None)"
echo "TS_FUNNEL_OK=$(tailscale funnel status 2>/dev/null | grep -qi 'Funnel on' && tailscale funnel status 2>/dev/null | grep -q '8000' && echo 1 || echo 0)"
echo "ERR_10M=$(journalctl -u ptc-smartvoice-master --since '10 minutes ago' --no-pager 2>/dev/null | grep -iE 'ERROR|Traceback' | wc -l)"
echo "SQLITE_OK=$("$PYBIN" -c 'import sqlite3; c=sqlite3.connect("file:/var/lib/orangepi-pa/pa_schedule.db?mode=ro", uri=True); print(c.execute("PRAGMA integrity_check").fetchone()[0])' 2>/dev/null || echo err)"
echo "HAS_TOKEN=$(grep -qE '^NODE_TOKEN=.+' /opt/orangepi-pa/.env 2>/dev/null && echo 1 || echo 0)"
"""
    client = _open_ssh_client(clean_host, username, password, port=port)
    try:
        _, out, err = _ssh_exec(client, diag_script, timeout=30.0)
        kv: dict[str, str] = {}
        for ln in out.splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                kv[k.strip()] = v.strip()

        checks: list[dict[str, Any]] = [
            {"id": "svc_master", "name": "บริการเครื่องแม่ (ptc-smartvoice-master)", "ok": kv.get("SVC_MASTER") == "active", "detail": kv.get("SVC_MASTER", "-")},
            {"id": "health_api", "name": "API พอร์ต 8000 (/api/health)", "ok": kv.get("HEALTH_HTTP") == "200", "detail": f"HTTP {kv.get('HEALTH_HTTP', '000')}"},
            {"id": "svc_wifi", "name": "Wi-Fi Watchdog กันหลุด", "ok": kv.get("SVC_WIFI") == "active", "detail": kv.get("SVC_WIFI", "-")},
            {"id": "svc_zram", "name": "หน่วยความจำเสริม ZRAM", "ok": kv.get("SVC_ZRAM") == "active", "detail": kv.get("SVC_ZRAM", "-")},
            {"id": "ram", "name": "RAM คงเหลือ", "ok": int(kv.get("RAM_AVAIL_MB") or 0) >= 80, "detail": f"{kv.get('RAM_AVAIL_MB', '0')} MB"},
            {"id": "disk", "name": "พื้นที่ SD การ์ด", "ok": int(kv.get("DISK_USED_PCT") or 100) < 85, "detail": f"ใช้ไป {kv.get('DISK_USED_PCT', '?')}% (ว่าง {kv.get('DISK_FREE_GB', '?')})"},
            {"id": "timezone", "name": "โซนเวลา (Asia/Bangkok)", "ok": "Bangkok" in kv.get("TZ", "") or "+07" in kv.get("TZ", ""), "detail": kv.get("TZ", "-")},
            {"id": "gateway", "name": "การเชื่อมต่อเราเตอร์ (Gateway)", "ok": kv.get("GW_OK") == "1", "detail": "เชื่อมต่อปกติ" if kv.get("GW_OK") == "1" else "Ping เกตเวย์ไม่ตอบ"},
            {"id": "journal", "name": "ข้อผิดพลาดใน Log (10 นาทีล่าสุด)", "ok": int(kv.get("ERR_10M") or 0) == 0, "detail": f"{kv.get('ERR_10M', '0')} รายการ"},
            {"id": "sqlite", "name": "ความสมบูรณ์ฐานข้อมูล SQLite & Token", "ok": kv.get("SQLITE_OK") == "ok" and kv.get("HAS_TOKEN") == "1", "detail": f"DB={kv.get('SQLITE_OK', 'err')}, Token={'OK' if kv.get('HAS_TOKEN') == '1' else 'MISSING'}"},
            {"id": "tailscale_funnel", "name": "ลิงก์ควบคุมระยะไกล (Tailscale Funnel :443→8000)", "ok": kv.get("TS_STATE") == "Running" and kv.get("TS_FUNNEL_OK") == "1", "detail": "เปิดใช้งานแล้ว" if (kv.get("TS_STATE") == "Running" and kv.get("TS_FUNNEL_OK") == "1") else f"State={kv.get('TS_STATE', 'None')}, Funnel={'ON' if kv.get('TS_FUNNEL_OK') == '1' else 'OFF'}"},
        ]

        healed_actions: list[str] = []
        if auto_heal:
            heal_cmds: list[str] = []
            if kv.get("SVC_MASTER") != "active" or kv.get("HEALTH_HTTP") != "200":
                heal_cmds.append("systemctl restart ptc-smartvoice-master.service")
                healed_actions.append("รีสตาร์ตบริการเครื่องแม่ ptc-smartvoice-master")
            if kv.get("SVC_WIFI") != "active":
                heal_cmds.append("systemctl enable --now ptc-wifi-watchdog.timer 2>/dev/null || true")
                healed_actions.append("เปิด Wi-Fi Watchdog กันหลุด")
            if kv.get("SVC_TS") != "active":
                heal_cmds.append("systemctl enable --now tailscaled.service 2>/dev/null || true")
                healed_actions.append("เปิดบริการ Tailscale")
            if int(kv.get("DISK_USED_PCT") or 0) >= 85:
                heal_cmds.append("journalctl --vacuum-size=30M 2>/dev/null || true")
                healed_actions.append("ล้าง Journal Log เกิน 30MB เพื่อคืนพื้นที่")
            if "Bangkok" not in kv.get("TZ", ""):
                heal_cmds.append("timedatectl set-timezone Asia/Bangkok 2>/dev/null || ln -sf /usr/share/zoneinfo/Asia/Bangkok /etc/localtime")
                healed_actions.append("ตั้งโซนเวลาเป็น Asia/Bangkok")
            if kv.get("TS_STATE") == "Running" and kv.get("TS_FUNNEL_OK") != "1":
                heal_cmds.append("timeout 8 tailscale funnel --bg 8000 </dev/null >/dev/null 2>&1 || true")
                healed_actions.append("ซิงก์ Tailscale Funnel พอร์ต 8000")
            if heal_cmds:
                joined = "; ".join(heal_cmds)
                full_heal = f"{prefix}bash -c {shlex.quote(joined)}" if prefix else joined
                _ssh_exec(client, full_heal, timeout=45.0)

        passed = sum(1 for c in checks if c["ok"])
        return {
            "ok": True,
            "host": clean_host,
            "passed": passed,
            "total": len(checks),
            "checks": checks,
            "tailscale_state": kv.get("TS_STATE", "None"),
            "healed_actions": healed_actions,
            "stdout": out,
            "stderr": err,
        }
    finally:
        client.close()


def ssh_fast_sync_master(
    host: str,
    username: str,
    password: str,
    repo_root: Path,
    port: int = 22,
    on_log: Any = None,
) -> dict[str, Any]:
    """Update app/ and static/ on the master. The Pi backs up first and rolls back by itself if the new code does not start."""
    clean_host = _assert_not_protected_board(host)
    from tools import safe_update

    return safe_update.update_master(repo_root, clean_host, username, password, port=port, on_log=on_log or (lambda _line: None))


def _find_arduino_cli() -> Path | None:
    candidates = [
        Path.home() / "AppData/Local/Programs/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe",
    ]
    which = shutil.which("arduino-cli")
    if which:
        candidates.insert(0, Path(which))
    for p in candidates:
        if p.is_file():
            return p
    return None


def _find_esptool() -> Path | None:
    """Locate esptool binary for high-speed 921600-baud direct binary flashing."""
    for name in ("esptool", "esptool.exe", "esptool.py"):
        found = shutil.which(name)
        if found:
            return Path(found)
    ard15 = Path.home() / "AppData/Local/Arduino15/packages/esp32/tools/esptool_py"
    if ard15.is_dir():
        matches = sorted(ard15.rglob("esptool.exe"), reverse=True)
        if matches:
            return matches[0]
    linux_ard = Path.home() / ".arduino15/packages/esp32/tools/esptool_py"
    if linux_ard.is_dir():
        matches = sorted(linux_ard.rglob("esptool"), reverse=True)
        if matches:
            return matches[0]
    return None


def _find_boot_app0() -> Path | None:
    """Locate Espressif boot_app0.bin for clean OTA partition table initialization."""
    for base in (
        Path.home() / "AppData/Local/Arduino15/packages/esp32/hardware/esp32",
        Path.home() / ".arduino15/packages/esp32/hardware/esp32",
    ):
        if base.is_dir():
            matches = sorted(base.rglob("boot_app0.bin"), reverse=True)
            if matches:
                return matches[0]
    return None


def _get_esp32_bin_cache_root() -> Path:
    root = Path(tempfile.gettempdir()) / "ptc_esp32c3_bin_cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _get_esp32_fixed_sketch_dir() -> Path:
    """Deterministic sketch folder path so arduino-cli NEVER busts its incremental build cache."""
    d = Path(tempfile.gettempdir()) / "ptc_esp32c3_workspace" / "ptc_esp32c3_pa_node"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Written to each board separately, so they never go into the program that all boards share
_PER_BOARD_DEFINES = (
    "WIFI_SSID", "WIFI_PASSWORD", "MASTER_HOST", "MASTER_PORT", "MASTER_USE_TLS", "NODE_ID", "NODE_NAME", "OLED_ZONE_LABEL", "NODE_TOKEN",
)


def shared_esp32_config(src_dir: Path) -> bytes:
    """config.h as edited, but with the template's values for everything that belongs to one board."""
    template, edited = src_dir / "config.h.example", src_dir / "config.h"
    if not edited.is_file():
        return template.read_bytes() if template.is_file() else b""
    text = edited.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    if not template.is_file():
        return text.encode("utf-8")
    line_of = re.compile(r"^[ \t]*#define[ \t]+(\w+)\b.*$", re.M)
    wanted = {match[1]: match[0] for match in line_of.finditer(template.read_text(encoding="utf-8-sig").replace("\r\n", "\n"))}
    text = line_of.sub(lambda m: wanted.get(m[1], "") if m[1] in _PER_BOARD_DEFINES else m[0], text)
    present = {match[1] for match in line_of.finditer(text)}
    missing = [line for name, line in wanted.items() if name not in present]
    return "\n".join([text.rstrip("\n"), *missing, ""]).encode("utf-8")


def compute_esp32_firmware_hash(repo_root: Path | str) -> str:
    """Compute content SHA-256 of ESP32-C3 C++/H firmware sources (independent of per-board NVS settings)."""
    src_dir = Path(repo_root) / "firmware" / "esp32c3_pa_node" / "src"
    h = hashlib.sha256()
    h.update(b"esp32c3-min_spiffs-cdc-v1\n")
    for f in sorted(src_dir.glob("*")):
        if not f.is_file():
            continue
        if f.name == "config.h":
            continue  # counted below, without what belongs to one board
        if f.suffix in (".h", ".cpp"):
            h.update(f.name.encode("utf-8") + b"\0")
            h.update(f.read_bytes())
            h.update(b"\n")
    h.update(b"config.h\0" + shared_esp32_config(src_dir))
    return h.hexdigest()


# The first build after an edit compiles everything: 8 minutes was measured on a busy college computer
ESP32_BUILD_SECONDS = 1200.0


def _is_valid_esp32_app_bin(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size < 1024:
            return False
        with path.open("rb") as f:
            return f.read(1) == b"\xE9"
    except OSError:
        return False


def compile_esp32_firmware_cached(
    repo_root: Path | str,
    on_log: Any = None,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Compile universal ESP32-C3 firmware binary ONCE per source SHA-256 and reuse forever (0s on cache hit)."""
    fw_hash = compute_esp32_firmware_hash(repo_root)
    cache_dir = _get_esp32_bin_cache_root() / fw_hash
    app_bin = cache_dir / "app.bin"
    bl_bin = cache_dir / "bootloader.bin"
    pt_bin = cache_dir / "partitions.bin"
    ba0_bin = cache_dir / "boot_app0.bin"

    if _is_valid_esp32_app_bin(app_bin) and bl_bin.is_file() and pt_bin.is_file():
        if callable(on_log):
            on_log(f"[TURBO CACHE HIT] ใช้ไฟล์ไบนารีคอมไพล์แล้ว ({fw_hash[:10]}) — ข้ามขั้นตอนคอมไพล์ 100%!", "stdout")
        if callable(on_progress):
            on_progress(70, "พบไบนารีแคชพร้อมแฟลชทันที (0 วิ)...")
        return {
            "ok": True,
            "cache_hit": True,
            "firmware_hash": fw_hash,
            "cache_dir": cache_dir,
            "app_bin": app_bin,
            "bootloader_bin": bl_bin,
            "partitions_bin": pt_bin,
            "boot_app0_bin": ba0_bin if ba0_bin.is_file() else _find_boot_app0(),
            "output_lines": [],
        }

    cli = _find_arduino_cli()
    if not cli:
        pio_dir = Path(repo_root) / "firmware" / "esp32c3_pa_node"
        pio_exe = shutil.which("pio")
        pio_cmd: list[str] | None = None
        if (pio_dir / "platformio.ini").is_file():
            if pio_exe:
                pio_cmd = [pio_exe, "run"]
            else:
                import importlib.util
                if importlib.util.find_spec("platformio") is not None:
                    pio_cmd = [sys.executable, "-m", "platformio", "run"]
        if not pio_cmd:
            return {"ok": False, "error": "ไม่พบ arduino-cli บนเครื่อง (กรุณาติดตั้ง Arduino IDE)"}
        if callable(on_progress):
            on_progress(35, "ไม่พบ arduino-cli — กำลังคอมไพล์ด้วย PlatformIO...")
        proc = subprocess.run(
            pio_cmd,
            cwd=str(pio_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ESP32_BUILD_SECONDS,
            **_subprocess_hidden_kwargs(),
        )
        output_lines = [ln for ln in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines() if ln.strip()]
        if callable(on_log):
            for ln in output_lines:
                on_log(ln, "stdout")
        if proc.returncode != 0:
            tail = output_lines[-3:]
            return {"ok": False, "error": " | ".join(tail) if tail else f"PlatformIO build failed (exit={proc.returncode})", "output_lines": output_lines}
        pio_build = pio_dir / ".pio" / "build" / "esp32c3_pa_node"
        built_app = pio_build / "firmware.bin"
        built_bl = pio_build / "bootloader.bin"
        built_pt = pio_build / "partitions.bin"
        if not (built_app.is_file() and built_bl.is_file() and built_pt.is_file()):
            return {"ok": False, "error": "ไม่พบไฟล์ .bin หลังคอมไพล์ด้วย PlatformIO", "output_lines": output_lines}
        cache_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(built_app, app_bin)
        shutil.copy2(built_bl, bl_bin)
        shutil.copy2(built_pt, pt_bin)
        found_ba0 = _find_boot_app0()
        if found_ba0 and found_ba0.is_file():
            shutil.copy2(found_ba0, ba0_bin)
        return {
            "ok": True,
            "cache_hit": False,
            "firmware_hash": fw_hash,
            "cache_dir": cache_dir,
            "app_bin": app_bin,
            "bootloader_bin": bl_bin,
            "partitions_bin": pt_bin,
            "boot_app0_bin": ba0_bin if ba0_bin.is_file() else found_ba0,
            "output_lines": output_lines,
        }

    src_dir = Path(repo_root) / "firmware" / "esp32c3_pa_node" / "src"
    tpl_cfg = src_dir / "config.h.example"
    if not tpl_cfg.is_file():
        tpl_cfg = src_dir / "config.h"
    if not tpl_cfg.is_file():
        return {"ok": False, "error": "ไม่พบไฟล์ config.h.example หรือ config.h"}

    sketch_dir = _get_esp32_fixed_sketch_dir()
    build_cache_dir = Path(tempfile.gettempdir()) / "ptc_esp32c3_build_cache"
    build_cache_dir.mkdir(parents=True, exist_ok=True)
    ino_name = "ptc_esp32c3_pa_node.ino"
    fqbn = "esp32:esp32:esp32c3:CDCOnBoot=cdc,PartitionScheme=min_spiffs"

    if callable(on_progress):
        on_progress(20, f"เตรียมซอร์สโค้ดเฟิร์มแวร์ ({fw_hash[:8]})...")

    # Copy sources cleanly without touching mtime if bytes are identical (maximizes incremental compile cache!)
    for f in src_dir.glob("*"):
        if not f.is_file():
            continue
        if f.name == "config.h":
            continue
        if f.suffix in (".h", ".cpp"):
            dst = sketch_dir / (ino_name if f.name == "main.cpp" else f.name)
            src_bytes = f.read_bytes()
            if not dst.is_file() or dst.read_bytes() != src_bytes:
                dst.write_bytes(src_bytes)

    cfg_dst = sketch_dir / "config.h"
    tpl_bytes = shared_esp32_config(src_dir)
    if not cfg_dst.is_file() or cfg_dst.read_bytes() != tpl_bytes:
        cfg_dst.write_bytes(tpl_bytes)

    cmd = [
        str(cli), "compile",
        "--fqbn", fqbn,
        "--build-path", str(build_cache_dir),
        str(sketch_dir),
    ]
    if callable(on_progress):
        on_progress(35, "กำลังแปลงโปรแกรม ESP32 ครั้งแรกหลังแก้ใช้เวลา 2 ถึง 10 นาที อย่าเพิ่งปิด")

    output_lines: list[str] = []
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_subprocess_hidden_kwargs(),
    )
    start_ts = time.monotonic()
    timeout_sec = ESP32_BUILD_SECONDS
    timed_out = False
    if proc.stdout is not None:
        for raw_ln in proc.stdout:
            ln = raw_ln.rstrip("\r\n")
            if ln:
                output_lines.append(ln)
                if callable(on_log):
                    on_log(ln, "stdout")
                low = ln.lower()
                if ("linking" in low or "sketch uses" in low) and callable(on_progress):
                    on_progress(68, "คอมไพล์สำเร็จ กำลังบันทึกแคชไบนารี...")
            if time.monotonic() - start_ts > timeout_sec:
                timed_out = True
                proc.kill()
                break
    remaining = max(1.0, timeout_sec - (time.monotonic() - start_ts))
    try:
        rc = proc.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        rc = -1

    if timed_out:
        return {"ok": False, "error": "แปลงโปรแกรมนานเกิน 20 นาที ปิดโปรแกรมอื่นแล้วลองใหม่ ส่วนที่ทำไปแล้วจะไม่เริ่มใหม่", "output_lines": output_lines}
    if rc != 0:
        faults = [ln for ln in output_lines if re.search(r"\berror:", ln)]
        if faults:
            # The compiler names its own copy of the file; people need the file and the line
            err_msg = "โค้ด ESP32 ผิด: " + " | ".join(re.sub(r"^.*[\\/]", "", ln).replace("ptc_esp32c3_pa_node.ino", "main.cpp") for ln in faults[:3])
            return {"ok": False, "error": err_msg, "output_lines": output_lines}
        tail = [ln for ln in output_lines if ln.strip()][-3:]
        err_msg = " | ".join(tail) if tail else f"คอมไพล์เฟิร์มแวร์ไม่สำเร็จ (exit={rc})"
        return {"ok": False, "error": err_msg, "output_lines": output_lines}

    built_app = build_cache_dir / f"{ino_name}.bin"
    built_bl = build_cache_dir / f"{ino_name}.bootloader.bin"
    built_pt = build_cache_dir / f"{ino_name}.partitions.bin"
    if not (built_app.is_file() and built_bl.is_file() and built_pt.is_file()):
        return {"ok": False, "error": "ไม่พบไฟล์ .bin หลังคอมไพล์", "output_lines": output_lines}

    cache_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built_app, app_bin)
    shutil.copy2(built_bl, bl_bin)
    shutil.copy2(built_pt, pt_bin)
    found_ba0 = _find_boot_app0()
    if found_ba0 and found_ba0.is_file():
        shutil.copy2(found_ba0, ba0_bin)
    (cache_dir / "manifest.json").write_text(
        json.dumps(
            {
                "hash": fw_hash,
                "fw_version": "3.2.0",
                "app_offset": "0x10000",
                "built_at": time.time(),
                "app_bytes": app_bin.stat().st_size,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        "ok": True,
        "cache_hit": False,
        "firmware_hash": fw_hash,
        "cache_dir": cache_dir,
        "app_bin": app_bin,
        "bootloader_bin": bl_bin,
        "partitions_bin": pt_bin,
        "boot_app0_bin": ba0_bin if ba0_bin.is_file() else found_ba0,
        "output_lines": output_lines,
    }


def esp32_list_ports() -> list[dict[str, Any]]:
    """List USB serial ports on Windows using arduino-cli (with PowerShell fallback)."""
    cli = _find_arduino_cli()
    if cli:
        try:
            proc = subprocess.run(
                [str(cli), "board", "list", "--format", "json"],
                capture_output=True, text=True, timeout=15, **_subprocess_hidden_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                detected = data.get("detected_ports") or []
                out: list[dict[str, Any]] = []
                for item in detected:
                    p = item.get("port") or {}
                    addr = str(p.get("address") or "")
                    props = p.get("properties") or {}
                    vid = str(props.get("vid") or "").upper()
                    pid = str(props.get("pid") or "").upper()
                    if addr.upper().startswith("COM"):
                        is_esp = ("303A" in vid) or ("10C4" in vid) or ("1A86" in vid)
                        out.append({
                            "port": addr,
                            "label": str(p.get("label") or addr),
                            "vid": vid,
                            "pid": pid,
                            "is_esp32": is_esp,
                        })
                out.sort(key=lambda x: (not x["is_esp32"], x["port"]))
                return out
        except Exception:
            pass
    # Windows PowerShell fallback when arduino-cli is not installed (Win32_SerialPort + Win32_PnPEntity for USB-CDC)
    if os.name == "nt":
        try:
            ps_cmd = (
                "$ports = @(); "
                "try { $ports += Get-CimInstance Win32_SerialPort | ForEach-Object { [pscustomobject]@{DeviceID=$_.DeviceID; Name=$_.Name; PNPDeviceID=$_.PNPDeviceID} } } catch {}; "
                "try { Get-CimInstance Win32_PnPEntity -Filter \"Name LIKE '%(COM%'\" | ForEach-Object { "
                "  if ($_.Name -match '\\((COM\\d+)\\)') { $ports += [pscustomobject]@{DeviceID=$Matches[1]; Name=$_.Name; PNPDeviceID=$_.PNPDeviceID} } "
                "} } catch {}; "
                "$ports | Sort-Object DeviceID -Unique | ConvertTo-Json -Compress"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=8, **_subprocess_hidden_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = json.loads(proc.stdout)
                items = raw if isinstance(raw, list) else [raw]
                out = []
                for it in items:
                    addr = str(it.get("DeviceID") or "").strip()
                    name = str(it.get("Name") or addr)
                    pnp = str(it.get("PNPDeviceID") or "").upper()
                    if addr.upper().startswith("COM"):
                        is_esp = ("VID_303A" in pnp) or ("VID_10C4" in pnp) or ("VID_1A86" in pnp)
                        out.append({"port": addr, "label": name, "vid": "", "pid": "", "is_esp32": is_esp})
                out.sort(key=lambda x: (not x["is_esp32"], x["port"]))
                return out
        except Exception:
            pass
    return []


def esp32_inspect_lan(ip: str, timeout: float = 3.0) -> dict[str, Any]:
    """Query ESP32-C3 lightweight HTTP info endpoint on port 8081."""
    clean_ip = str(ip or "").strip()
    if not clean_ip:
        raise ValueError("กรุณาระบุเลข IP ของ ESP32")
    req = urllib.request.Request(f"http://{clean_ip}:8081/api/info", method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        data["ok"] = True
        return data


def _clean_host_only(raw_host: Any) -> str:
    txt = str(raw_host or "").strip()
    if not txt:
        return ""
    return re.sub(r"^(?:https?|wss?)://", "", txt, flags=re.IGNORECASE).split("/", 1)[0].split(":", 1)[0].strip()


def normalize_wifi_profiles(profiles: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize up to 4 ESP32 Wi-Fi+Master roaming profiles, stripping :port and enforcing safety guards."""
    if not profiles or not isinstance(profiles, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in profiles:
        if len(out) >= 4:
            break
        if not isinstance(item, dict):
            continue
        ssid = str(item.get("ssid") or "").strip()
        if not ssid or ssid in seen:
            continue
        mhost = _clean_host_only(item.get("master_host"))
        if mhost:
            _assert_not_protected_board(mhost)
        wpass = str(item.get("pass") if "pass" in item else item.get("wifi_pass", ""))
        if 0 < len(wpass) < 8:
            raise ValueError(f"รหัสผ่าน Wi-Fi '{ssid}' ต้องยาวอย่างน้อย 8 ตัวอักษร (WPA2/WPA3)")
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
        out.append(entry)
        seen.add(ssid)
    return out


def build_esp32_provision_payload(
    node_id: str,
    node_name: str,
    oled_label: str,
    wifi_ssid: str,
    wifi_pass: str,
    master_host: str,
    master_port: int = 8000,
    node_token: str = "",
    reset_network_to_dhcp: bool = True,
    wifi_mode: str = "auto",
    preferred_ssid: str = "",
    wifi_profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build Serial JSON 'provision' command to overwrite ESP32-C3 NVS cleanly (supports 4-slot Wi-Fi + auto/manual)."""
    clean_host = _clean_host_only(master_host)
    if clean_host:
        _assert_not_protected_board(clean_host)
    clean_pass = str(wifi_pass or "")
    mode = str(wifi_mode or "auto").strip().lower()
    if mode not in ("auto", "manual"):
        mode = "auto"
    payload: dict[str, Any] = {
        "cmd": "provision",
        "node_id": str(node_id or "").strip() or "esp32-zone-1",
        "node_name": str(node_name or "").strip() or "โซน 1",
        "oled_label": str(oled_label or "").strip() or "PTC",
        "wifi_ssid": str(wifi_ssid or "").strip(),
        "wifi_pass": clean_pass,
        "master_host": clean_host,
        "master_port": int(master_port or 8000),
        "wifi_mode": mode,
        "preferred_ssid": str(preferred_ssid or "").strip(),
    }
    norm_profiles = normalize_wifi_profiles(wifi_profiles)
    if norm_profiles:
        payload["wifi_profiles"] = norm_profiles
    if str(node_token or "").strip():
        payload["node_token"] = str(node_token).strip()
    if reset_network_to_dhcp:
        payload["ip_mode"] = "dhcp"
        payload["static_ip"] = ""
    return payload


def _send_esp32_serial_provision_windows_ps(com_port: str, payload_json: str) -> tuple[bool, str]:
    """Fast UTF-8 Serial JSON exchange via Windows .NET SerialPort (chunked <=48B writes prevent ESP32-C3 HWCDC RX overflow, DtrEnable=False prevents USB reset)."""
    import base64

    b64_payload = base64.b64encode(("\n" + payload_json + "\n").encode("utf-8")).decode("ascii")
    clean_port = str(com_port).strip().replace("'", "")
    ps_script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        f"$bytes = [System.Convert]::FromBase64String('{b64_payload}'); "
        f"$sp = New-Object System.IO.Ports.SerialPort '{clean_port}', 115200, 'None', 8, 'One'; "
        "$sp.Encoding = [System.Text.Encoding]::UTF8; "
        "$sp.DtrEnable = $false; $sp.RtsEnable = $false; "
        "$sp.ReadTimeout = 600; $sp.WriteTimeout = 1500; "
        "$sp.Open(); "
        "try { "
        "  Start-Sleep -Milliseconds 80; "
        "  $sp.DiscardInBuffer(); "
        "  for ($i = 0; $i -lt $bytes.Length; $i += 48) { "
        "    $n = [Math]::Min(48, $bytes.Length - $i); "
        "    $sp.Write($bytes, $i, $n); "
        "    if ($i + $n -lt $bytes.Length) { Start-Sleep -Milliseconds 25 } "
        "  } "
        "  $deadline = [DateTime]::UtcNow.AddMilliseconds(1500); "
        "  $buf = ''; "
        "  while ([DateTime]::UtcNow -lt $deadline) { "
        "    if ($sp.BytesToRead -gt 0) { "
        "      $buf += $sp.ReadExisting(); "
        "      if ($buf -match '\\{\"ok\":[^\\r\\n]*\\}') { break } "
        "    } else { Start-Sleep -Milliseconds 25 } "
        "  } "
        "  Write-Output ($buf.Trim()); "
        "} finally { $sp.Close(); }"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, **_subprocess_hidden_kwargs(),
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and '{"ok":' in out:
        return True, out
    err = (proc.stderr or out or f"ไม่ได้รับคำตอบ JSON จากบอร์ดบน {com_port} (exit={proc.returncode})").strip()
    return False, err


def _send_esp32_serial_provision(com_port: str, payload: dict[str, Any], wait_sec: float = 1.2) -> tuple[bool, str]:
    """Wait briefly for ESP32-C3 USB-CDC and send JSON command/provision line with chunked pacing and verified ACK."""
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    line = ("\n" + payload_json + "\n").encode("utf-8")
    if wait_sec > 0:
        time.sleep(wait_sec)

    try:
        import serial  # type: ignore
    except Exception:
        serial = None

    last_err = ""
    for _ in range(5):
        if serial is not None:
            try:
                ser = serial.Serial()
                ser.port = str(com_port).strip()
                ser.baudrate = 115200
                ser.timeout = 0.5
                ser.write_timeout = 1.5
                ser.dtr = False
                ser.rts = False
                ser.open()
                try:
                    time.sleep(0.08)
                    ser.reset_input_buffer()
                    for i in range(0, len(line), 48):
                        ser.write(line[i : i + 48])
                        ser.flush()
                        if i + 48 < len(line):
                            time.sleep(0.025)
                    deadline = time.monotonic() + 1.5
                    buf = ""
                    while time.monotonic() < deadline:
                        chunk = ser.read(ser.in_waiting or 1).decode("utf-8", errors="ignore")
                        if chunk:
                            buf += chunk
                            if '{"ok":' in buf and "}" in buf[buf.find('{"ok":'):]:
                                break
                    if '{"ok":' in buf:
                        return True, buf.strip()
                    last_err = buf.strip() or f"ไม่ได้รับ JSON ACK จาก {com_port}"
                finally:
                    ser.close()
            except Exception as exc:
                last_err = str(exc)
            time.sleep(0.5)
        elif os.name == "nt":
            ok, msg = _send_esp32_serial_provision_windows_ps(com_port, payload_json)
            if ok:
                return True, msg
            last_err = msg
            time.sleep(0.5)
        else:
            return False, "ไม่พบโมดูล pyserial (ข้ามการส่งค่า NVS ผ่านสาย)"
    return False, f"ไม่สามารถอัปเดต NVS ผ่านพอร์ต {com_port}: {last_err}"


def esp32_read_info_usb(com_port: str) -> dict[str, Any]:
    """Read live board config & status directly over USB-CDC Serial in <0.5s (no Wi-Fi needed)."""
    t0 = time.monotonic()
    ok, raw = _send_esp32_serial_provision(com_port, {"cmd": "get_info"}, wait_sec=0.0)
    elapsed = round(time.monotonic() - t0, 3)
    if not ok:
        return {"ok": False, "port": com_port, "error": raw, "elapsed_sec": elapsed}
    for ln in reversed(raw.splitlines()):
        s = ln.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    parsed["port"] = com_port
                    parsed["elapsed_sec"] = elapsed
                    return parsed
            except Exception:
                continue
    return {"ok": True, "port": com_port, "raw": raw, "elapsed_sec": elapsed}


def esp32_provision_usb(
    com_port: str,
    node_id: str,
    node_name: str,
    oled_label: str,
    wifi_ssid: str,
    wifi_pass: str,
    master_host: str,
    master_port: int = 8000,
    node_token: str = "",
    reset_network_to_dhcp: bool = True,
    repo_root: Path | str | None = None,
    wifi_mode: str = "auto",
    preferred_ssid: str = "",
    wifi_profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Zero-Flash Ultra-Fast USB Config Edit: updates ESP32-C3 NVS over Serial in <1s without compiling or flashing!"""
    t0 = time.monotonic()
    eff_token = str(node_token or "").strip()
    if not eff_token and repo_root is not None:
        eff_token = read_env_file(Path(repo_root) / ".env").get("NODE_TOKEN", "").strip()
    clean_host = _clean_host_only(master_host)
    if clean_host:
        _assert_not_protected_board(clean_host)
    payload = build_esp32_provision_payload(
        node_id=node_id,
        node_name=node_name,
        oled_label=oled_label,
        wifi_ssid=wifi_ssid,
        wifi_pass=wifi_pass,
        master_host=clean_host,
        master_port=int(master_port or 8000),
        node_token=eff_token,
        reset_network_to_dhcp=reset_network_to_dhcp,
        wifi_mode=wifi_mode,
        preferred_ssid=preferred_ssid,
        wifi_profiles=wifi_profiles,
    )
    ok, msg = _send_esp32_serial_provision(com_port, payload, wait_sec=0.1)
    elapsed = round(time.monotonic() - t0, 3)
    return {
        "ok": ok,
        "mode": "usb_nvs_instant",
        "port": com_port,
        "node_id": payload["node_id"],
        "node_name": payload["node_name"],
        "wifi_mode": payload["wifi_mode"],
        "preferred_ssid": payload["preferred_ssid"],
        "nvs_synced": ok,
        "elapsed_sec": elapsed,
        "message": msg,
        **({} if ok else {"error": msg}),
    }


def esp32_set_wifi_mode_usb(
    com_port: str,
    wifi_mode: str = "auto",
    preferred_ssid: str = "",
    wifi_profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Switch ESP32-C3 Wi-Fi mode ('auto' | 'manual') and optional 4-slot roaming list via USB Serial in <1s."""
    t0 = time.monotonic()
    mode = str(wifi_mode or "auto").strip().lower()
    if mode not in ("auto", "manual"):
        raise ValueError("wifi_mode ต้องเป็น 'auto' หรือ 'manual'")
    pref = str(preferred_ssid or "").strip()
    if mode == "manual" and not pref:
        raise ValueError("โหมด manual ต้องระบุชื่อ Wi-Fi (preferred_ssid)")
    payload: dict[str, Any] = {
        "cmd": "set_wifi_mode",
        "wifi_mode": mode,
        "preferred_ssid": pref,
    }
    if wifi_profiles is not None:
        payload["wifi_profiles"] = normalize_wifi_profiles(wifi_profiles)
    ok, msg = _send_esp32_serial_provision(com_port, payload, wait_sec=0.1)
    elapsed = round(time.monotonic() - t0, 3)
    return {
        "ok": ok,
        "port": com_port,
        "wifi_mode": mode,
        "preferred_ssid": pref,
        "elapsed_sec": elapsed,
        "message": msg,
        **({} if ok else {"error": msg}),
    }


def esp32_ota_update(
    ip: str,
    bin_path: Path | str,
    node_token: str = "",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Stream compiled .bin directly to ESP32-C3 HTTP OTA endpoint (:8081/api/ota) over Wi-Fi in ~5-8s."""
    t0 = time.monotonic()
    clean_ip = _assert_not_protected_board(ip)
    bp = Path(bin_path)
    if not bp.is_file():
        return {"ok": False, "ip": clean_ip, "error": f"ไม่พบไฟล์เฟิร์มแวร์ {bp}"}
    fw_bytes = bp.read_bytes()
    if len(fw_bytes) < 1024 or len(fw_bytes) > 1_966_080:
        return {
            "ok": False,
            "ip": clean_ip,
            "error": f"ขนาดไฟล์เฟิร์มแวร์ไม่ถูกต้อง ({len(fw_bytes)} ไบต์; ต้องอยู่ระหว่าง 1KB - 1.875MB)",
        }
    if fw_bytes[0] != 0xE9:
        return {
            "ok": False,
            "ip": clean_ip,
            "error": f"ไฟล์เฟิร์มแวร์ไม่ถูกต้อง (Invalid ESP32 magic byte 0x{fw_bytes[0]:02X}, expected 0xE9)",
        }
    headers = {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(fw_bytes)),
    }
    if str(node_token or "").strip():
        headers["x-node-token"] = str(node_token).strip()
    req = urllib.request.Request(
        f"http://{clean_ip}:8081/api/ota",
        data=fw_bytes,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip().startswith("{") else {"ok": True, "raw": raw}
            data["ip"] = clean_ip
            data["bytes"] = len(fw_bytes)
            data["elapsed_sec"] = round(time.monotonic() - t0, 3)
            return data
    except urllib.error.HTTPError as he:
        body = ""
        try:
            body = he.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return {"ok": False, "ip": clean_ip, "status": he.code, "error": body or str(he), "elapsed_sec": round(time.monotonic() - t0, 3)}
    except Exception as exc:
        return {"ok": False, "ip": clean_ip, "error": str(exc), "elapsed_sec": round(time.monotonic() - t0, 3)}


def esp32_ota_fleet_update(
    repo_root: Path | str,
    targets: list[dict[str, Any]],
    node_token: str = "",
    max_workers: int = 8,
    on_log: Any = None,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Compile once (or 0s cache hit) and push Wi-Fi OTA updates to multiple ESP32-C3 boards in parallel."""
    t0 = time.monotonic()
    compiled = compile_esp32_firmware_cached(repo_root, on_log=on_log, on_progress=on_progress)
    if not compiled.get("ok"):
        return compiled
    app_bin = compiled["app_bin"]
    eff_token = str(node_token or "").strip() or read_env_file(Path(repo_root) / ".env").get("NODE_TOKEN", "").strip()
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(targets) or 1))) as pool:
        futs = {}
        for t in targets:
            ip = str(t.get("ip") or "").strip()
            tok = str(t.get("node_token") or eff_token).strip()
            if ip:
                futs[pool.submit(esp32_ota_update, ip, app_bin, tok)] = ip
        for fut in as_completed(futs):
            ip = futs[fut]
            try:
                results[ip] = fut.result()
            except Exception as exc:
                results[ip] = {"ok": False, "ip": ip, "error": str(exc)}
    ok_cnt = sum(1 for r in results.values() if r.get("ok"))
    return {
        "ok": ok_cnt == len(results) and len(results) > 0,
        "cache_hit": bool(compiled.get("cache_hit")),
        "firmware_hash": compiled.get("firmware_hash"),
        "ok_count": ok_cnt,
        "total_count": len(results),
        "results": results,
        "elapsed_sec": round(time.monotonic() - t0, 3),
    }


def esp32_flash_usb(
    repo_root: Path,
    com_port: str,
    wifi_ssid: str,
    wifi_pass: str,
    master_host: str,
    master_port: int = 8000,
    node_id: str = "esp32-zone-1",
    node_name: str = "Zone 1 - ESP32 PA",
    oled_label: str = "PTC",
    node_token: str = "",
    reset_network_to_dhcp: bool = True,
    erase_nvs: bool = False,
    app_only: bool = False,
    provision_nvs: bool = True,
    on_log: Any = None,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Turbo ESP32-C3 USB Flasher: Content-Addressed Binary Cache (0s compile on cache hit) + 921600-baud esptool + instant NVS sync."""
    total_start = time.monotonic()

    def _emit_cb_log(line: str, stream: str = "stdout") -> None:
        if callable(on_log):
            try:
                on_log(line, stream)
            except Exception:
                pass

    def _emit_cb_progress(pct: int, label: str) -> None:
        if callable(on_progress):
            try:
                on_progress(pct, label)
            except Exception:
                pass

    clean_node_id = str(node_id or "").strip() or "esp32-zone-1"
    m_num = re.search(r"(\d+)$", clean_node_id)
    zone_num = m_num.group(1) if m_num else "1"
    clean_node_name = str(node_name or "").strip() or f"โซน {zone_num}"
    clean_oled_label = str(oled_label or "").strip() or "PTC"
    raw_host = str(master_host or "").strip()
    clean_master_host = re.sub(r"^(?:https?|wss?)://", "", raw_host, flags=re.IGNORECASE).split("/", 1)[0].split(":", 1)[0].strip()
    if clean_master_host:
        _assert_not_protected_board(clean_master_host)

    eff_token = str(node_token or "").strip()
    if not eff_token:
        eff_token = read_env_file(Path(repo_root) / ".env").get("NODE_TOKEN", "").strip()

    compiled = compile_esp32_firmware_cached(
        repo_root=repo_root,
        on_log=_emit_cb_log,
        on_progress=_emit_cb_progress,
    )
    if not compiled.get("ok"):
        return {
            "ok": False,
            "port": com_port,
            "error": compiled.get("error", "คอมไพล์เฟิร์มแวร์ไม่สำเร็จ"),
            "stdout": "\n".join(compiled.get("output_lines") or []),
            "stderr": "",
        }

    output_lines: list[str] = list(compiled.get("output_lines") or [])
    cache_hit = bool(compiled.get("cache_hit"))
    fw_hash = str(compiled.get("firmware_hash") or "")
    esptool_bin = _find_esptool()
    cli = _find_arduino_cli()

    if esptool_bin:
        cmd = [
            str(esptool_bin),
            "--chip", "esp32c3",
            "--port", str(com_port).strip(),
            "--baud", "921600",
            "--before", "default-reset",
            "--after", "hard-reset",
        ]
        if erase_nvs:
            _emit_cb_progress(75, f"กำลังล้างแฟลชทั้งหมดบน {com_port}...")
            erase_proc = subprocess.run(
                [str(esptool_bin), "--chip", "esp32c3", "--port", str(com_port).strip(), "--baud", "921600", "erase-flash"],
                capture_output=True, text=True, timeout=60, **_subprocess_hidden_kwargs(),
            )
            if erase_proc.returncode != 0:
                err_txt = (erase_proc.stderr or erase_proc.stdout or "").strip() or f"exit code {erase_proc.returncode}"
                return {
                    "ok": False,
                    "port": com_port,
                    "error": f"ล้างแฟลชบน {com_port} ไม่สำเร็จ: {err_txt}",
                    "stdout": erase_proc.stdout or "",
                    "stderr": erase_proc.stderr or "",
                }
            app_only = False
        cmd.extend(["write-flash", "-z", "--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", "4MB"])
        if app_only:
            cmd.extend(["0x10000", str(compiled["app_bin"])])
        else:
            cmd.extend(["0x0", str(compiled["bootloader_bin"]), "0x8000", str(compiled["partitions_bin"])])
            if compiled.get("boot_app0_bin") and Path(compiled["boot_app0_bin"]).is_file():
                cmd.extend(["0xe000", str(compiled["boot_app0_bin"])])
            cmd.extend(["0x10000", str(compiled["app_bin"])])
    elif cli:
        fqbn = "esp32:esp32:esp32c3:CDCOnBoot=cdc,PartitionScheme=min_spiffs"
        if erase_nvs:
            fqbn += ",EraseFlash=all"
        cmd = [
            str(cli), "upload",
            "--fqbn", fqbn,
            "-p", str(com_port).strip(),
            "--input-file", str(compiled["app_bin"]),
        ]
    else:
        return {"ok": False, "error": "ไม่พบ esptool หรือ arduino-cli สำหรับแฟลชบอร์ด"}

    _emit_cb_progress(80, f"กำลังแฟลชเฟิร์มแวร์ความเร็วสูง (921600 baud) ลง {com_port}...")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_subprocess_hidden_kwargs(),
    )
    start_ts = time.monotonic()
    timeout_sec = 90.0
    timed_out = False
    if proc.stdout is not None:
        for raw_ln in proc.stdout:
            ln = raw_ln.rstrip("\r\n")
            if ln:
                output_lines.append(ln)
                _emit_cb_log(ln, "stdout")
                low = ln.lower()
                if "hash of data verified" in low or "hard resetting" in low:
                    _emit_cb_progress(92, "แฟลชเสร็จแล้ว กำลังรีบูตบอร์ดลูก...")
            if time.monotonic() - start_ts > timeout_sec:
                timed_out = True
                proc.kill()
                break
    remaining = max(1.0, timeout_sec - (time.monotonic() - start_ts))
    try:
        returncode = proc.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        returncode = -1

    stdout_text = "\n".join(output_lines)
    nvs_synced = False
    if returncode == 0 and not timed_out and provision_nvs:
        _emit_cb_progress(95, f"กำลังอัปเดตค่า NVS ความเร็วสูงผ่านสาย {com_port}...")
        prov_payload = build_esp32_provision_payload(
            node_id=clean_node_id,
            node_name=clean_node_name,
            oled_label=clean_oled_label,
            wifi_ssid=wifi_ssid,
            wifi_pass=wifi_pass,
            master_host=clean_master_host,
            master_port=int(master_port or 8000),
            node_token=eff_token,
            reset_network_to_dhcp=reset_network_to_dhcp,
        )
        nvs_synced, prov_msg = _send_esp32_serial_provision(com_port, prov_payload, wait_sec=1.2)
        prov_line = f"[NVS Provision] ok={nvs_synced}: {prov_msg}"
        _emit_cb_log(prov_line, "stdout" if nvs_synced else "stderr")
        stdout_text += f"\n{prov_line}\n"
    elif returncode == 0 and not timed_out and not provision_nvs:
        nvs_synced = True

    ok = (returncode == 0) and (not timed_out)
    elapsed_sec = round(time.monotonic() - total_start, 2)
    res: dict[str, Any] = {
        "ok": ok,
        "port": com_port,
        "node_id": clean_node_id,
        "node_name": clean_node_name,
        "oled_label": clean_oled_label,
        "nvs_synced": nvs_synced,
        "cache_hit": cache_hit,
        "firmware_hash": fw_hash,
        "elapsed_sec": elapsed_sec,
        "streamed": callable(on_log),
        "stdout": stdout_text,
        "stderr": "",
    }
    if not ok:
        if timed_out:
            res["error"] = f"หมดเวลาการแฟลชพอร์ต {com_port} (เกิน 90 วินาที)"
        else:
            tail = [ln for ln in output_lines if ln.strip()][-3:]
            res["error"] = " | ".join(tail) if tail else f"แฟลชบอร์ดลูกลง {com_port} ไม่สำเร็จ (exit={returncode})"
    return res
