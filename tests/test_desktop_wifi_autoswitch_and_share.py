"""Playwright E2E TDD Suite for Task 5:
1. Desktop App auto-switches Master IP by current Windows Wi-Fi SSID:
   - HOME_WIFI_5GHz -> 192.168.1.142
   - SITE_WIFI    -> 192.168.102.98
   - Unknown/4G -> Tailscale Remote HTTPS fallback (https://ptc-master-2.example.ts.net)
2. Desktop App renders Tailscale Remote Share Card with Copy button & offline SVG QR code.
3. Desktop App renders ESP32 Multi-Wi-Fi 4-slot editor + AUTO/MANUAL mode controller.
4. Web SPA (static/index.html) loads /api/network/remote-share and renders Tailscale share URL + SVG QR code.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
DESKTOP_HTML = ROOT_DIR / "desktop-rust" / "dist" / "index.html"


def _make_desktop_tauri_mock(wifi_ssid: str, reachable_hosts: list[str], funnel_url: str) -> str:
    return f"""
    window.__TAURI__ = {{
      core: {{
        invoke: async (cmd, args) => {{
          window.__invoked = window.__invoked || [];
          window.__invoked.push({{ cmd, args }});
          if (cmd === 'check_environment') {{
            return {{ has_python: true, python_cmd: 'python', local_lan_ip: '192.168.1.252', standalone_mode: false }};
          }}
          if (cmd === 'get_current_wifi_ssid') {{
            return {{ ssid: {wifi_ssid!r}, connected: Boolean({wifi_ssid!r}) }};
          }}
          if (cmd === 'scan_lan_boards') {{
            return [];
          }}
          if (cmd === 'show_main_window') {{
            return true;
          }}
          if (cmd === 'run_bridge_job') {{
            const op = args && args.op;
            const p = (args && args.params) || {{}};
            if (op === 'load_env') {{
              return {{ NODE_TOKEN: 'tok', PA_API_KEY: '' }};
            }}
            if (op === 'fetch_nodes') {{
              const bu = String(p.base_url || '');
              const ok = {reachable_hosts!r}.some(h => bu.includes(h));
              if (!ok) throw new Error('unreachable ' + bu);
              return {{
                nodes: [
                  {{
                    node_id: 'esp32-zone-1',
                    name: 'โซน 1',
                    ip: '192.168.1.151',
                    online: true,
                    state: 'STANDBY',
                    fw_version: '3.2.0',
                    wifi_mode: 'auto',
                    active_ssid: 'HOME_WIFI_2.4GHz',
                    wifi_profiles: [
                      {{ ssid: 'HOME_WIFI_2.4GHz', master_host: '192.168.1.142', master_port: 8000, has_pass: true }},
                      {{ ssid: 'SITE_WIFI', master_host: '192.168.102.98', master_port: 8000, has_pass: true }}
                    ]
                  }}
                ]
              }};
            }}
            if (op === 'ssh_check_master_health') {{
              return {{
                ok: true,
                services: {{ master: 'active', tailscaled: 'active', wifi_watchdog: 'active', zram: 'active' }},
                ram_avail_mb: '220',
                zram_free_mb: '250',
                funnel_active: true,
                funnel_url: {funnel_url!r},
                tailscale_dns: 'ptc-master-2.example.ts.net'
              }};
            }}
            if (op === 'esp32_set_wifi_mode') {{
              return {{ ok: true, wifi_mode: p.wifi_mode, preferred_ssid: p.preferred_ssid || '' }};
            }}
            return {{ ok: true }};
          }}
          return {{}};
        }}
      }},
      event: {{ listen: async () => (() => {{}}) }},
      window: {{ getCurrentWindow: () => ({{ minimize: () => {{}}, toggleMaximize: () => {{}}, close: () => {{}} }}) }},
      dialog: {{ open: async () => null, save: async () => null }},
      opener: {{ openUrl: async () => null }}
    }};
    """


def test_desktop_wifi_autoswitch_tailscale_qr_and_esp32_wifi_mode_ui() -> None:
    funnel = "https://ptc-master-2.example.ts.net"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            # Case 1: HOME_WIFI_5GHz -> auto-switches to 192.168.1.142
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(_make_desktop_tauri_mock("HOME_WIFI_5GHz", ["192.168.1.142"], funnel))
            page.goto(DESKTOP_HTML.as_uri(), wait_until="load")
            page.wait_for_timeout(700)

            res_home = page.evaluate("""async () => {
                const host = document.getElementById('inputHost')?.value || '';
                const shareUrl = document.getElementById('remoteShareUrlInput')?.value || '';
                const hasQrSvg = Boolean(document.querySelector('#remoteShareQrBox svg'));
                const hasWifiMode = Boolean(document.getElementById('espWifiModeSelect'));
                const hasSlots = Boolean(document.getElementById('espWifiSlotsList'));
                return { host, shareUrl, hasQrSvg, hasWifiMode, hasSlots };
            }""")
            assert res_home["host"] == "192.168.1.142", f"Expected 192.168.1.142 on HOME_WIFI_5GHz, got {res_home}"
            assert res_home["hasQrSvg"] is True, "Desktop Remote Share QR SVG missing!"
            assert res_home["hasWifiMode"] is True and res_home["hasSlots"] is True, "ESP32 Multi-Wi-Fi UI missing!"
            assert not errors, f"Desktop page errors on HOME_WIFI: {errors}"
            page.close()

            # Case 2: SITE_WIFI -> auto-switches to 192.168.102.98
            page2 = browser.new_page(viewport={"width": 1366, "height": 900})
            page2.add_init_script(_make_desktop_tauri_mock("SITE_WIFI", ["192.168.102.98"], funnel))
            page2.goto(DESKTOP_HTML.as_uri(), wait_until="load")
            page2.wait_for_timeout(700)
            host_iot = page2.evaluate("() => document.getElementById('inputHost')?.value || ''")
            assert host_iot == "192.168.102.98", f"Expected 192.168.102.98 on SITE_WIFI, got {host_iot}"
            page2.close()

            # Case 3: Unknown external Wi-Fi -> falls back to Tailscale HTTPS Remote URL
            page3 = browser.new_page(viewport={"width": 1366, "height": 900})
            page3.add_init_script(_make_desktop_tauri_mock("Cafe_Free_WiFi", ["ptc-master-2.example.ts.net"], funnel))
            page3.goto(DESKTOP_HTML.as_uri(), wait_until="load")
            page3.wait_for_timeout(700)
            base_url_remote = page3.evaluate("() => getMasterBaseUrl()")
            assert base_url_remote == funnel, f"Expected Tailscale fallback {funnel}, got {base_url_remote}"
            page3.close()
        finally:
            browser.close()


def test_web_spa_renders_tailscale_remote_share_card_and_offline_qr() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="ptc_spa_share_"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    env = dict(os.environ)
    env.update({
        "ADMIN_PASSWORD": "",
        "ADMIN_PASSWORD_HASH": "",
        "PA_API_KEY": "",
        "DISPATCH_ONLY": "false",
        "DB_PATH": str(tmp_dir / "spa.db"),
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("Server failed to start")

        page_errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_function("typeof loadWebRemoteShareInfo === 'function'", timeout=30000)
            res = page.evaluate("""async () => {
                if (typeof loadWebRemoteShareInfo === 'function') {
                    await loadWebRemoteShareInfo(true);
                }
                return {
                    hasCard: Boolean(document.getElementById('settingsRemoteShareCard')),
                    urlVal: document.getElementById('webRemoteShareUrl')?.value || '',
                    hasSvg: Boolean(document.querySelector('#webRemoteShareQr svg')),
                };
            }""")
            browser.close()
        assert res["hasCard"] is True, "Web SPA missing settingsRemoteShareCard"
        assert res["urlVal"].startswith("http"), f"Web SPA share URL empty: {res}"
        assert res["hasSvg"] is True, "Web SPA missing offline SVG QR code"
        assert not page_errors, f"Web SPA page errors: {page_errors}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
