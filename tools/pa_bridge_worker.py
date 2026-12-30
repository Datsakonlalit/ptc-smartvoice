#!/usr/bin/env python3
"""
PTC SmartVoice Auto-PA — UTF-8 NDJSON Sidecar Bridge Worker for Rust (Tauri v2).
Reads one JSON command per line from stdin, emits structured NDJSON events
(log, progress, result) to stdout, and delegates board operations to
tools/master_manager_core.py with strict Defense-in-Depth safety checks.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from urllib.parse import urlparse

from tools import master_manager_core as core

STEP_RE = re.compile(r"\[(\d+)/(\d+)\]\s*(.+)")

WORKER_MUTATING_OPS = {
    "ssh_set_static_ip",
    "ssh_configure_wifi_always_on",
    "ssh_delete_saved_wifi",
    "ssh_setup_master_lite",
    "ssh_enable_tailscale_funnel",
    "ssh_poll_tailscale_and_funnel",
    "ssh_install_tailscale",
    "ssh_diagnose_and_heal",
    "ssh_fast_sync_master",
    "ssh_backup_master_bundle",
    "ssh_restore_master_bundle",
    "ssh_reboot_board",
    "ssh_cleanup_child",
    "ssh_auto_setup_child",
    "toggle_node",
    "control_node_relay",
    "control_node_volume",
    "rename_node",
    "delete_node",
    "node_config",
    "node_action",
    "batch_repoint_nodes",
    "storage_delete_file",
    "storage_prune_cache",
    "storage_toggle_lock",
    "master_emergency_stop",
    "esp32_update_config",
    "esp32_direct_config",
    "esp32_flash_usb",
    "esp32_provision_usb",
    "esp32_set_wifi_mode",
    "esp32_ota_update",
    "esp32_ota_fleet_update",
}

TARGET_HOST_KEYS = (
    "host",
    "ip",
    "static_ip",
    "static_ip_cidr",
    "target_host",
    "dest_host",
    "master_host",
    "master_url",
    "base_url",
)


def _extract_host_from_value(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if "://" in text:
        parsed = urlparse(text)
        return (parsed.hostname or "").strip()
    return text.split("/", 1)[0].split(":", 1)[0].strip()


def _assert_not_protected_target(op: str, params: dict[str, Any]) -> None:
    if op not in WORKER_MUTATING_OPS:
        return
    for key in TARGET_HOST_KEYS:
        if key in params:
            candidate = _extract_host_from_value(params.get(key))
            if candidate in core.PROTECTED_BOARD_IPS:
                raise PermissionError(
                    f"ระบบป้องกันชั้น Python บล็อกคำสั่ง '{op}' ไปยังบอร์ดหลักเดิม {candidate} เด็ดขาด ({key})"
                )
    targets = params.get("targets")
    if isinstance(targets, list):
        for idx, item in enumerate(targets):
            if isinstance(item, dict):
                for key in TARGET_HOST_KEYS:
                    if key in item:
                        candidate = _extract_host_from_value(item.get(key))
                        if candidate in core.PROTECTED_BOARD_IPS:
                            raise PermissionError(
                                f"ระบบป้องกันชั้น Python บล็อกคำสั่ง '{op}' ไปยังบอร์ดหลักเดิม {candidate} เด็ดขาด (targets[{idx}].{key})"
                            )
            elif isinstance(item, str):
                candidate = _extract_host_from_value(item)
                if candidate in core.PROTECTED_BOARD_IPS:
                    raise PermissionError(
                        f"ระบบป้องกันชั้น Python บล็อกคำสั่ง '{op}' ไปยังบอร์ดหลักเดิม {candidate} เด็ดขาด (targets[{idx}])"
                    )
    wifi_profiles = params.get("wifi_profiles")
    if isinstance(wifi_profiles, list):
        for idx, item in enumerate(wifi_profiles):
            if isinstance(item, dict) and "master_host" in item:
                candidate = _extract_host_from_value(item.get("master_host"))
                if candidate in core.PROTECTED_BOARD_IPS:
                    raise PermissionError(
                        f"ระบบป้องกันชั้น Python บล็อกคำสั่ง '{op}' ไปยังบอร์ดหลักเดิม {candidate} เด็ดขาด (wifi_profiles[{idx}].master_host)"
                    )


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _emit_log(job_id: str, line: str, stream: str = "stdout") -> None:
    _emit({"id": job_id, "type": "log", "stream": stream, "ts": int(time.time()), "line": line})
    m = STEP_RE.search(line)
    if m:
        step = int(m.group(1))
        total = max(1, int(m.group(2)))
        pct = min(99, int((step / total) * 100))
        _emit({"id": job_id, "type": "progress", "step": step, "total": total, "pct": pct, "label": m.group(3).strip()})


def _emit_result_logs(job_id: str, res: dict[str, Any]) -> None:
    if not res.get("streamed"):
        stdout = str(res.get("stdout") or "").strip()
        for ln in stdout.splitlines():
            if ln.strip():
                _emit_log(job_id, ln, "stdout")
    stderr = str(res.get("stderr") or "").strip()
    for ln in stderr.splitlines():
        if ln.strip():
            _emit_log(job_id, ln, "stderr")
    if res.get("notice"):
        _emit_log(job_id, str(res["notice"]))
    err_msg = str(res.get("error") or "").strip()
    if err_msg and err_msg not in stderr:
        _emit_log(job_id, err_msg, "stderr")


def handle_operation(job_id: str, op: str, params: dict[str, Any]) -> dict[str, Any]:
    _assert_not_protected_target(op, params)
    if op.startswith("ssh_") and params.get("host"):
        # People paste the web address (192.168.1.50:8000); SSH needs only the host part.
        params = {**params, "host": _extract_host_from_value(params["host"])}
    if op == "ping":
        return {"pong": True, "version": "2.0.0"}

    if op == "get_env":
        env_data = core.read_env_file(REPO_ROOT / ".env")
        return {
            "env": env_data,
            "lan_ip": core.get_local_lan_ip(),
            "server_running": core.is_master_server_running(8000),
        }

    if op == "save_env":
        current = core.read_env_file(REPO_ROOT / ".env")
        updates = params.get("env") or {}
        if isinstance(updates, dict):
            current.update({str(k): str(v) for k, v in updates.items()})
        core.write_env_file(REPO_ROOT / ".env", current)
        return {"saved": True}

    if op == "fetch_nodes":
        base_url = str(params.get("base_url") or "http://127.0.0.1:8000")
        api_key = str(params.get("api_key") or core.read_env_file(REPO_ROOT / ".env").get("PA_API_KEY", ""))
        return {"nodes": core.fetch_nodes(base_url=base_url, api_key=api_key)}

    if op == "toggle_node":
        base_url = str(params.get("base_url") or "http://127.0.0.1:8000")
        api_key = str(params.get("api_key") or core.read_env_file(REPO_ROOT / ".env").get("PA_API_KEY", ""))
        return core.toggle_node(str(params["node_id"]), bool(params["enabled"]), base_url=base_url, api_key=api_key)

    if op == "control_node_relay":
        base_url = str(params.get("base_url") or "http://127.0.0.1:8000")
        api_key = str(params.get("api_key") or core.read_env_file(REPO_ROOT / ".env").get("PA_API_KEY", ""))
        return core.control_node_relay(str(params["node_id"]), bool(params["state"]), base_url=base_url, api_key=api_key)

    if op == "control_node_volume":
        base_url = str(params.get("base_url") or "http://127.0.0.1:8000")
        api_key = str(params.get("api_key") or core.read_env_file(REPO_ROOT / ".env").get("PA_API_KEY", ""))
        return core.control_node_volume(str(params["node_id"]), int(params["volume"]), base_url=base_url, api_key=api_key)

    if op == "create_desktop_shortcut":
        return core.create_desktop_shortcut(REPO_ROOT)

    # --- SSH Remote Board Operations ---
    if op == "ssh_inspect":
        _emit_log(job_id, f"กำลังตรวจสอบเครือข่ายบอร์ด {params.get('host', '')}...")
        res = core.ssh_inspect_child_network(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_log(job_id, f"ตรวจพบ Hostname={res.get('hostname')} Gateway={res.get('gateway') or '-'}")
        return res

    if op == "ssh_check_master_health":
        _emit_log(job_id, f"กำลังเช็กสถานะบริการและหน่วยความจำบน {params.get('host', '')}...")
        res = core.ssh_check_master_health(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_set_static_ip":
        _emit_log(job_id, f"กำลังตั้งค่าไอพีถาวร {params.get('static_ip_cidr')} บน {params.get('host')}...")
        res = core.ssh_set_child_static_ip(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            iface=str(params.get("iface") or "wlan0"),
            static_ip_cidr=str(params["static_ip_cidr"]),
            gateway=str(params["gateway"]),
            dns=str(params.get("dns") or "8.8.8.8 1.1.1.1"),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_configure_wifi_always_on":
        _emit_log(job_id, f"กำลังตั้งไวไฟจำถาวร ({params.get('ssid')}) + ตัวเฝ้าระวัง 30 วิ บน {params.get('host')}...")
        res = core.ssh_configure_wifi_always_on(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            ssid=str(params["ssid"]),
            wifi_password=str(params.get("wifi_password") or ""),
            iface=str(params.get("iface") or "wlan0"),
            priority=int(params.get("priority") or 100),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_list_saved_wifi":
        return core.ssh_list_saved_wifi(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )

    if op == "ssh_delete_saved_wifi":
        res = core.ssh_delete_saved_wifi(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            con_name=str(params.get("con_name") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_setup_master_lite":
        token = str(params.get("node_token") or "").strip() or core.read_env_file(REPO_ROOT / ".env").get("NODE_TOKEN") or core.generate_secret(24)
        _emit_log(job_id, f"กำลังอัปโหลดและติดตั้งเครื่องแม่แบบเบาบน {params.get('host')}...")
        res = core.ssh_setup_master_orangepi_lite(
            base_dir=REPO_ROOT,
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            node_token=token,
            wifi_ssid=str(params.get("wifi_ssid") or ""),
            wifi_password=str(params.get("wifi_password") or ""),
            ts_authkey=str(params.get("ts_authkey") or ""),
            ts_hostname=str(params.get("ts_hostname") or "ptc-master"),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_enable_tailscale_funnel":
        _emit_log(job_id, f"กำลังเปิดลิงก์ระยะไกล ({params.get('hostname') or 'ptc-master'}) บน {params.get('host')}...")
        res = core.ssh_enable_tailscale_funnel(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            hostname=str(params.get("hostname") or "ptc-master"),
            ts_authkey=str(params.get("ts_authkey") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_backup_master_bundle":
        _emit_log(job_id, f"กำลังสำรองข้อมูล WAL-Safe จาก {params.get('host')}...")
        res = core.ssh_backup_master_bundle(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            output_zip_path=str(params["output_zip_path"]),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_restore_master_bundle":
        _emit_log(job_id, f"กำลังกู้คืนข้อมูลลงบอร์ด {params.get('host')}...")
        res = core.ssh_restore_master_bundle(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            input_zip_path=str(params["input_zip_path"]),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_reboot_board":
        _emit_log(job_id, f"กำลังสั่งรีบูตบอร์ด {params.get('host')} อย่างปลอดภัย...")
        res = core.ssh_reboot_board(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_cleanup_child":
        _emit_log(job_id, f"กำลังล้างไฟล์เก่าบนบอร์ด {params.get('host')}...")
        res = core.ssh_cleanup_child(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_diagnose_and_heal":
        auto_heal = bool(params.get("auto_heal", False))
        mode_lbl = "ตรวจ 10 จุด + ซ่อมอัตโนมัติ" if auto_heal else "ตรวจสุขภาพ 10 จุด"
        _emit_log(job_id, f"กำลัง{mode_lbl}บนบอร์ด {params.get('host')}...")
        res = core.ssh_diagnose_and_heal(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            auto_heal=auto_heal,
            port=int(params.get("port") or 22),
        )
        _emit_log(job_id, f"ผลตรวจ: ผ่าน {res.get('passed')}/{res.get('total')} จุด")
        for act in res.get("healed_actions") or []:
            _emit_log(job_id, f"[ซ่อมอัตโนมัติ] {act}")
        return res

    if op == "ssh_install_tailscale":
        _emit_log(job_id, f"กำลังติดตั้ง Tailscale บนบอร์ด {params.get('host')}...")
        res = core.ssh_install_tailscale(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            port=int(params.get("port") or 22),
        )
        _emit_result_logs(job_id, res)
        return res

    if op == "ssh_poll_tailscale_and_funnel":
        _emit_log(job_id, f"กำลังรอการล็อกอิน Tailscale บน {params.get('host')} เพื่อเปิดลิงก์ระยะไกลอัตโนมัติ...")
        res = core.ssh_poll_tailscale_and_funnel(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            hostname=str(params.get("hostname") or "ptc-master"),
            wait_seconds=int(params.get("wait_seconds") or 90),
            port=int(params.get("port") or 22),
        )
        if res.get("funnel_url"):
            _emit_log(job_id, f"เปิดลิงก์ระยะไกลสำเร็จ: {res['funnel_url']}")
        return res

    if op == "ssh_fast_sync_master":
        _emit_log(job_id, f"กำลังอัปเดตโปรแกรมบน Pi {params.get('host')}...")
        res = core.ssh_fast_sync_master(
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            repo_root=REPO_ROOT,
            port=int(params.get("port") or 22),
            on_log=lambda line: _emit_log(job_id, line),
        )
        return res

    if op == "ssh_auto_setup_child":
        _emit_log(job_id, f"กำลังติดตั้งบอร์ดลูก Orange Pi บน {params.get('host')}...")
        zone_name = str(
            params.get("zone_name")
            or params.get("node_name")
            or params.get("node_id")
            or "child-zone-1"
        )
        raw_master = str(params.get("master_host") or params.get("master_url") or "").strip()
        if "://" in raw_master:
            raw_master = raw_master.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
        res = core.ssh_auto_setup_child(
            base_dir=REPO_ROOT,
            host=str(params["host"]),
            username=str(params.get("username") or "root"),
            password=str(params.get("password") or ""),
            zone_name=zone_name,
            master_host=raw_master,
            node_token=str(params.get("node_token") or ""),
            gpio_pin=str(params.get("gpio_pin") or "PA20"),
            network_mode=str(params.get("network_mode") or "lan"),
            ts_authkey=str(params.get("ts_authkey") or ""),
            port=int(params.get("port") or 22),
            clean_old=bool(params.get("clean_old", False)),
        )
        _emit_result_logs(job_id, res)
        return res

    # --- Windows Local Tailscale ---
    if op == "win_tailscale_status":
        return core.get_tailscale_status()

    if op == "win_install_tailscale":
        _emit_log(job_id, "กำลังติดตั้ง Tailscale บนเครื่อง Windows...")
        res = core.install_tailscale_windows()
        if isinstance(res, dict):
            ok = bool(res.get("ok"))
            msg = str(
                res.get("message")
                or res.get("stdout")
                or res.get("stderr")
                or ("ติดตั้ง Tailscale สำเร็จ" if ok else "ติดตั้ง Tailscale ไม่สำเร็จ")
            ).strip()
        else:
            ok = bool(res)
            msg = str(res)
        _emit_log(job_id, msg)
        return {"ok": ok, "message": msg}

    # --- ESP32-C3 Fleet, USB Flash & Remote Control ---
    if op == "esp32_list_ports":
        ports = core.esp32_list_ports()
        return {"ports": ports}

    if op == "esp32_inspect_lan":
        _emit_log(job_id, f"กำลังตรวจสอบ ESP32 ที่ {params.get('ip')}:8081...")
        return core.esp32_inspect_lan(str(params["ip"]))

    if op == "esp32_read_info_usb":
        return core.esp32_read_info_usb(str(params["com_port"]))

    if op == "esp32_provision_usb":
        _emit_log(job_id, f"กำลังอัปเดตค่า NVS ด่วนผ่าน USB {params.get('com_port')} (ไม่ต้องแฟลช)...")
        return core.esp32_provision_usb(
            com_port=str(params["com_port"]),
            node_id=str(params.get("node_id") or "esp32-zone-1"),
            node_name=str(params.get("node_name") or ""),
            oled_label=str(params.get("oled_label") or "PTC"),
            wifi_ssid=str(params.get("wifi_ssid") or ""),
            wifi_pass=str(params.get("wifi_pass") or ""),
            master_host=str(params.get("master_host") or ""),
            master_port=int(params.get("master_port") or 8000),
            node_token=str(params.get("node_token") or ""),
            reset_network_to_dhcp=bool(params.get("reset_network_to_dhcp", True)),
            repo_root=REPO_ROOT,
            wifi_mode=str(params.get("wifi_mode") or "auto"),
            preferred_ssid=str(params.get("preferred_ssid") or ""),
            wifi_profiles=params.get("wifi_profiles"),
        )

    if op == "esp32_set_wifi_mode":
        com_port = str(params.get("com_port") or "").strip()
        if com_port:
            _emit_log(job_id, f"กำลังตั้งค่าโหมด Wi-Fi ({params.get('wifi_mode', 'auto')}) ผ่าน USB {com_port}...")
            return core.esp32_set_wifi_mode_usb(
                com_port=com_port,
                wifi_mode=str(params.get("wifi_mode") or "auto"),
                preferred_ssid=str(params.get("preferred_ssid") or ""),
                wifi_profiles=params.get("wifi_profiles"),
            )
        base_url = str(params.get("base_url") or "").strip().rstrip("/")
        node_id = quote(str(params["node_id"]), safe="")
        api_key = str(params.get("api_key") or "").strip()
        url = f"{base_url}/api/nodes/{node_id}/wifi-mode"
        body_obj = {
            "wifi_mode": str(params.get("wifi_mode") or "auto"),
            "preferred_ssid": str(params.get("preferred_ssid") or ""),
        }
        if params.get("wifi_profiles") is not None:
            body_obj["wifi_profiles"] = core.normalize_wifi_profiles(params.get("wifi_profiles"))
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        req = urllib.request.Request(url, data=json.dumps(body_obj).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    if op == "esp32_ota_update":
        _emit_log(job_id, f"กำลังอัปเดตเฟิร์มแวร์ไร้สาย (Wi-Fi OTA) ไปยัง {params.get('ip')}...")
        compiled = core.compile_esp32_firmware_cached(
            REPO_ROOT,
            on_log=lambda ln, stream="stdout": _emit_log(job_id, ln, stream),
            on_progress=lambda pct, label: _emit(
                {"id": job_id, "type": "progress", "step": pct, "total": 100, "pct": pct, "label": label}
            ),
        )
        if not compiled.get("ok"):
            return compiled
        tok = str(params.get("node_token") or "").strip() or core.read_env_file(REPO_ROOT / ".env").get("NODE_TOKEN", "")
        return core.esp32_ota_update(str(params["ip"]), compiled["app_bin"], node_token=tok)

    if op == "esp32_ota_fleet_update":
        targets = params.get("targets") or []
        _emit_log(job_id, f"กำลังอัปเดตเฟิร์มแวร์ไร้สายพร้อมกัน {len(targets)} บอร์ด (Parallel Wi-Fi OTA)...")
        return core.esp32_ota_fleet_update(
            repo_root=REPO_ROOT,
            targets=list(targets),
            node_token=str(params.get("node_token") or ""),
            on_log=lambda ln, stream="stdout": _emit_log(job_id, ln, stream),
            on_progress=lambda pct, label: _emit(
                {"id": job_id, "type": "progress", "step": pct, "total": 100, "pct": pct, "label": label}
            ),
        )

    if op == "esp32_flash_usb":
        _emit_log(job_id, f"กำลังแฟลชบอร์ดลูกความเร็วสูงลงพอร์ต {params.get('com_port')}...")
        res = core.esp32_flash_usb(
            repo_root=REPO_ROOT,
            com_port=str(params["com_port"]),
            wifi_ssid=str(params["wifi_ssid"]),
            wifi_pass=str(params["wifi_pass"]),
            master_host=str(params["master_host"]),
            master_port=int(params.get("master_port") or 8000),
            node_id=str(params.get("node_id") or "esp32-zone-1"),
            node_name=str(params.get("node_name") or ""),
            oled_label=str(params.get("oled_label") or ""),
            node_token=str(params.get("node_token") or ""),
            reset_network_to_dhcp=bool(params.get("reset_network_to_dhcp", True)),
            erase_nvs=bool(params.get("erase_nvs", False)),
            app_only=bool(params.get("app_only", False)),
            provision_nvs=bool(params.get("provision_nvs", True)),
            on_log=lambda ln, stream="stdout": _emit_log(job_id, ln, stream),
            on_progress=lambda pct, label: _emit(
                {"id": job_id, "type": "progress", "step": pct, "total": 100, "pct": pct, "label": label}
            ),
        )
        _emit_result_logs(job_id, res)
        return res

    # --- Master HTTP Proxy Ops (Node Config, Actions, Storage, Emergency Stop, Batch Migration) ---
    if op in (
        "esp32_update_config",
        "esp32_direct_config",
        "batch_repoint_nodes",
        "rename_node",
        "delete_node",
        "node_action",
        "master_emergency_stop",
        "master_health_http",
        "master_storage_info",
        "storage_delete_file",
        "storage_prune_cache",
        "storage_toggle_lock",
    ):
        import urllib.request
        from urllib.parse import quote

        if op == "esp32_direct_config":
            ip = str(params["ip"]).strip()
            node_token = str(params.get("node_token") or core.read_env_file(REPO_ROOT / ".env").get("NODE_TOKEN", ""))
            headers = {"Content-Type": "application/json"}
            if node_token:
                headers["x-node-token"] = node_token
            body_obj = {}
            for k, v in params.items():
                if k == "node_token_new" and v is not None:
                    body_obj["node_token"] = v
                elif k not in ("ip", "node_token") and v is not None:
                    body_obj[k] = v
            req = urllib.request.Request(
                f"http://{ip}:8081/api/config",
                data=json.dumps(body_obj).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return json.loads(resp.read().decode("utf-8"))

        base_url = str(params.get("base_url") or "http://127.0.0.1:8000").rstrip("/")
        api_key = str(params.get("api_key") or core.read_env_file(REPO_ROOT / ".env").get("PA_API_KEY", ""))
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key

        method = "POST"
        if op == "esp32_update_config":
            node_id = quote(str(params["node_id"]), safe="")
            url = f"{base_url}/api/nodes/{node_id}/config"
            body_obj = {k: v for k, v in params.items() if k not in ("base_url", "api_key", "node_id")}
        elif op == "batch_repoint_nodes":
            url = f"{base_url}/api/nodes/batch-config"
            body_obj = {k: v for k, v in params.items() if k not in ("base_url", "api_key")}
        elif op == "rename_node":
            node_id = quote(str(params["node_id"]), safe="")
            url = f"{base_url}/api/nodes/{node_id}/rename"
            body_obj = {"name": str(params.get("name") or "").strip()}
        elif op == "delete_node":
            method = "DELETE"
            node_id = quote(str(params["node_id"]), safe="")
            url = f"{base_url}/api/nodes/{node_id}"
            body_obj = None
        elif op == "node_action":
            node_id = quote(str(params["node_id"]), safe="")
            url = f"{base_url}/api/nodes/{node_id}/action"
            body_obj = {"action": str(params.get("action") or "self_test")}
        elif op == "master_emergency_stop":
            url = f"{base_url}/api/emergency-stop"
            body_obj = {}
        elif op == "master_health_http":
            method = "GET"
            url = f"{base_url}/api/health"
            body_obj = None
        elif op == "master_storage_info":
            method = "GET"
            url = f"{base_url}/api/system/storage"
            body_obj = None
        elif op == "storage_delete_file":
            url = f"{base_url}/api/system/storage/delete"
            body_obj = {"file_key": str(params["file_key"])}
        elif op == "storage_prune_cache":
            url = f"{base_url}/api/system/storage/prune"
            body_obj = {"mode": str(params.get("mode") or "cache")}
        else:
            url = f"{base_url}/api/system/storage/toggle-lock"
            body_obj = {"file_key": str(params["file_key"]), "auto_delete": bool(params.get("auto_delete", True))}

        data_bytes = json.dumps(body_obj).encode("utf-8") if body_obj is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    raise ValueError(f"ไม่รู้จักคำสั่ง: {op}")


def main() -> int:
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    except Exception:
        pass

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        job_id = "unknown"
        try:
            req = json.loads(line)
            job_id = str(req.get("id") or "job")
            op = str(req.get("op") or "").strip()
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            data = handle_operation(job_id, op, params)
            if isinstance(data, dict) and data.get("ok") is False:
                err_msg = str(
                    data.get("error")
                    or data.get("stderr")
                    or data.get("message")
                    or "คำสั่งล้มเหลว"
                ).strip()
                _emit({"id": job_id, "type": "result", "ok": False, "error": err_msg, "data": data})
            else:
                _emit({"id": job_id, "type": "progress", "step": 1, "total": 1, "pct": 100, "label": "เสร็จสิ้น"})
                _emit({"id": job_id, "type": "result", "ok": True, "data": data})
        except Exception as exc:
            _emit({"id": job_id, "type": "result", "ok": False, "error": str(exc)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
