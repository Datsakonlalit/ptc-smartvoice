"""Real-browser E2E + API verification for PTC Voice Desktop (Tauri) discovery,
overview child fleet rendering, step-by-step edit flows, and all 10 tabs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_HTML = REPO_ROOT / "desktop-rust" / "dist" / "index.html"


def _tauri_mock_script(scenario: dict) -> str:
    cfg = json.dumps(scenario, ensure_ascii=False)
    return f"""
    window.__TEST_SCENARIO__ = {cfg};
    window.__TEST_INVOKES__ = [];
    window.__TAURI__ = {{
      core: {{
        invoke: async (cmd, args) => {{
          window.__TEST_INVOKES__.push({{ cmd, args: args || {{}} }});
          const sc = window.__TEST_SCENARIO__;
          if (cmd === 'check_environment') {{
            return {{ has_repo: true, has_python: true, python_cmd: 'python', local_lan_ip: '192.168.1.100', standalone_mode: false }};
          }}
          if (cmd === 'show_main_window') {{
            return null;
          }}
          if (cmd === 'scan_lan_boards') {{
            return sc.lan_boards || [];
          }}
          if (cmd === 'check_ip_conflict') {{
            return {{ ip: args.targetIp, conflict: false, reason: 'IP นี้ว่างพร้อมใช้งาน', mac: '', source: 'free' }};
          }}
          if (cmd === 'run_bridge_job') {{
            const op = args.op;
            const params = args.params || {{}};
            if (op === 'get_env') {{
              return {{ env: {{ ADMIN_USERNAME: 'admin', NODE_TOKEN: 'tok-test', PA_API_KEY: 'key-test' }} }};
            }}
            if (op === 'master_health_http') {{
              if (sc.master_online) {{
                return {{ status: 'ok', ok: true, app_version: '3.2.0' }};
              }}
              throw new Error('Master offline');
            }}
            if (op === 'fetch_nodes') {{
              return {{ nodes: sc.master_nodes || [] }};
            }}
            if (op === 'esp32_inspect_lan') {{
              const info = (sc.esp32_info_by_ip || {{}})[params.ip];
              if (info) return info;
              throw new Error('No ESP32 at ' + params.ip);
            }}
            if (op === 'esp32_direct_config' || op === 'esp32_update_config' || op === 'rename_node' || op === 'node_action') {{
              return {{ ok: true, applied: true }};
            }}
            if (op === 'master_storage_info') {{
              return {{ disk: {{ free_mb: 500, total_mb: 1000, used_pct: 50 }}, summary: {{ cache_mb: 1, cache_limit_mb: 200, cache_count: 0 }}, files: [] }};
            }}
            return {{ ok: true }};
          }}
          return null;
        }}
      }},
      event: {{
        listen: async () => () => {{}}
      }},
      window: {{
        getCurrentWindow: () => ({{
          minimize: () => {{}},
          toggleMaximize: () => {{}},
          close: () => {{}}
        }})
      }},
      dialog: {{
        save: async () => null,
        open: async () => null
      }},
      opener: {{
        openUrl: async () => null
      }}
    }};
    """


def test_desktop_all_tabs_discovery_overview_and_step_by_step_edit():
    scenario = {
        "master_online": False,
        "master_nodes": [],
        "lan_boards": [
            {
                "ip": "192.168.1.144",
                "ssh_open": False,
                "esp32_open": True,
                "master_api_open": False,
                "protected": False,
                "role": "child",
                "label": "บอร์ดลูก (พร้อมเชื่อมต่อ)",
            }
        ],
        "esp32_info_by_ip": {
            "192.168.1.144": {
                "node_id": "esp32-zone-1",
                "name": "โซน 1 อาคารหลัก",
                "oled_label": "PTC1",
                "wifi_ssid": "PTC_WiFi_24",
                "ip": "192.168.1.144",
                "ip_mode": "dhcp",
                "static_ip": "",
                "gateway": "192.168.1.1",
                "subnet": "255.255.255.0",
                "mac": "AA:BB:CC:DD:EE:FF",
                "master_host": "192.168.1.142",
                "master_port": 8000,
                "ws_connected": False,
                "state": "STANDBY",
                "relay_on": False,
                "volume": 80,
                "rssi": -54,
                "free_heap_kb": 180,
                "fw_version": "3.2.0",
            }
        },
    }

    page_errors: list[str] = []
    console_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1366, "height": 860})
        page = context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.add_init_script(_tauri_mock_script(scenario))

        page.goto(DESKTOP_HTML.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(400)

        # 1. Click "ค้นหาบอร์ดใหม่" on Overview -> must log discovered boards AND show child in Overview fleet
        page.locator("#tab-overview button:has-text('ค้นหาบอร์ดใหม่')").click()
        page.wait_for_timeout(400)

        term_text = page.locator("#termLog").inner_text()
        assert "พบอุปกรณ์ในวงแลน 1 รายการ" in term_text, f"CMD missing scan summary: {term_text}"
        assert "192.168.1.144" in term_text, f"CMD missing child IP: {term_text}"
        assert "โซน 1 อาคารหลัก" in term_text, f"CMD missing inspected child name: {term_text}"

        fleet_text = page.locator("#ovChildFleetList").inner_text()
        assert "โซน 1 อาคารหลัก" in fleet_text, f"Overview fleet missing child: {fleet_text}"
        assert "192.168.1.144" in fleet_text, f"Overview fleet missing child IP: {fleet_text}"
        assert "พบ 1 ในวงแลน" in page.locator("#ovChildCountBadge").inner_text()

        # 2. Click the child chip on Overview -> must jump to Step-by-Step Child Edit and populate all fields
        page.locator("#ovChildFleetList .board-chip").first.click()
        page.wait_for_timeout(350)

        assert page.locator("#tab-child-edit").evaluate("el => el.classList.contains('active')")
        assert page.locator("#espInspectIp").input_value() == "192.168.1.144"
        assert page.locator("#espCfgNodeName").input_value() == "โซน 1 อาคารหลัก"
        assert page.locator("#espCfgOledLabel").input_value() == "PTC1"
        assert page.locator("#espCfgWifiSsid").input_value() == "PTC_WiFi_24"
        assert page.locator("#espCfgWifiPass").input_value() == ""
        assert page.locator("#espCfgMasterHost").input_value() == "192.168.1.142"
        assert "รหัสโซน (Node ID) มีไว้ทำไม?" in page.locator("#tab-child-edit").inner_text()
        assert "ยิงตรงวงแลน พอร์ต 8081" in page.locator("#espCfgTransportBadge").inner_text()

        # 3. Save with NEW name & OLED label, leaving wifi_pass EMPTY -> must NOT send wifi_pass!
        page.locator("#espCfgNodeName").fill("โซนหอประชุมใหญ่")
        page.locator("#espCfgOledLabel").fill("HALL1")
        page.locator("#tab-child-edit button:has-text('ตรวจ IP และบันทึกการตั้งค่าทั้งหมด')").click()
        page.wait_for_timeout(300)

        direct_calls = page.evaluate(
            "() => window.__TEST_INVOKES__.filter(x => x.cmd === 'run_bridge_job' && x.args.op === 'esp32_direct_config')"
        )
        assert len(direct_calls) == 1
        sent1 = direct_calls[0]["args"]["params"]
        assert sent1["node_name"] == "โซนหอประชุมใหญ่"
        assert sent1["oled_label"] == "HALL1"
        assert sent1["wifi_ssid"] == "PTC_WiFi_24"
        assert "wifi_pass" not in sent1, f"Empty wifi_pass must not be sent: {sent1}"

        # 4. Now fill a new Wi-Fi password -> must send wifi_pass and clear input afterwards
        page.locator("#espCfgWifiSsid").fill("PTC_New_Net")
        page.locator("#espCfgWifiPass").fill("newpass123")
        page.locator("#tab-child-edit button:has-text('ตรวจ IP และบันทึกการตั้งค่าทั้งหมด')").click()
        page.wait_for_timeout(300)

        direct_calls2 = page.evaluate(
            "() => window.__TEST_INVOKES__.filter(x => x.cmd === 'run_bridge_job' && x.args.op === 'esp32_direct_config')"
        )
        assert len(direct_calls2) == 2
        sent2 = direct_calls2[1]["args"]["params"]
        assert sent2["wifi_ssid"] == "PTC_New_Net"
        assert sent2["wifi_pass"] == "newpass123"
        assert page.locator("#espCfgWifiPass").input_value() == ""

        # 5. Visit ALL 10 tabs and verify zero errors & key elements present
        all_tabs = [
            "overview",
            "zones",
            "storage",
            "master-connect",
            "master-edit",
            "master-manage",
            "child-add",
            "child-edit",
            "child-manage",
            "app-settings",
        ]
        for tab_key in all_tabs:
            page.locator(f".nav-btn[data-tab='{tab_key}']").click()
            page.wait_for_timeout(120)
            assert page.locator(f"#tab-{tab_key}").evaluate("el => el.classList.contains('active')"), f"Tab {tab_key} failed to activate"

        # 6. Verify Master Edit Step 1 (rename alias) works
        page.locator(".nav-btn[data-tab='master-connect']").click()
        page.locator("#inputHost").fill("192.168.1.142")
        page.locator(".nav-btn[data-tab='master-edit']").click()
        page.wait_for_timeout(120)
        assert page.locator("#masterEditHostDisplay").input_value() == "192.168.1.142"
        page.locator("#masterEditAlias").fill("บอร์ดแม่อาคารอำนวยการ")
        page.locator("#tab-master-edit button:has-text('บันทึกชื่อเรียกบอร์ดแม่')").click()
        page.wait_for_timeout(150)
        assert "บอร์ดแม่อาคารอำนวยการ" in page.locator("#activeMasterSelect").inner_text()

        browser.close()

    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    assert console_errors == [], f"Console errors: {console_errors}"


def test_desktop_empty_lan_scan_and_master_online_edit():
    scenario = {
        "master_online": True,
        "master_nodes": [
            {
                "node_id": "esp32-zone-1",
                "name": "โซนเดิม",
                "ip": "192.168.1.144",
                "online": True,
                "relay_state": 0,
                "volume": 80,
                "fw_version": "3.2.0",
            }
        ],
        "lan_boards": [],
        "esp32_info_by_ip": {},
    }
    page_errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1366, "height": 860})
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.add_init_script(_tauri_mock_script(scenario))
        page.goto(DESKTOP_HTML.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(300)

        # Empty scan must log clearly in CMD instead of hanging on "กำลังค้นหา..."
        page.locator("#tab-overview button:has-text('ค้นหาบอร์ดใหม่')").click()
        page.wait_for_timeout(300)
        term_text = page.locator("#termLog").inner_text()
        assert "ไม่พบบอร์ดแม่หรือบอร์ดลูกในวงแลนนี้" in term_text

        browser.close()
    assert page_errors == []


def test_desktop_zones_empty_cache_invalidates_and_direct_save_syncs_overview():
    """Regression:
    1) Visiting Zones before LAN scan must not leave stale empty message after LAN child is discovered.
    2) Saving name/static IP via direct LAN :8081 must immediately sync Overview card and #espInspectIp.
    """
    scenario = {
        "master_online": False,
        "master_nodes": [],
        "lan_boards": [],
        "esp32_info_by_ip": {
            "192.168.1.144": {
                "node_id": "esp32-zone-1",
                "name": "โซนเดิม 1",
                "oled_label": "PTC1",
                "wifi_ssid": "PTC_WiFi_24",
                "ip": "192.168.1.144",
                "ip_mode": "dhcp",
                "static_ip": "",
                "gateway": "192.168.1.1",
                "subnet": "255.255.255.0",
                "mac": "AA:BB:CC:DD:EE:FF",
                "master_host": "192.168.1.142",
                "master_port": 8000,
                "ws_connected": False,
                "state": "STANDBY",
                "relay_on": False,
                "volume": 80,
                "rssi": -55,
                "free_heap_kb": 180,
                "fw_version": "3.2.0",
            }
        },
    }
    page_errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1366, "height": 860})
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.add_init_script(_tauri_mock_script(scenario))
        page.goto(DESKTOP_HTML.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(300)

        # Visit Zones BEFORE any child is found -> caches empty state
        page.locator(".nav-btn[data-tab='zones']").click()
        page.wait_for_timeout(150)
        assert "ยังไม่พบบอร์ดลูกเชื่อมต่อกับบอร์ดแม่ในขณะนี้" in page.locator("#zonesContainer").inner_text()

        # Now a child board appears on LAN; go back to Overview and scan
        page.evaluate("""() => {
            window.__TEST_SCENARIO__.lan_boards = [{
                ip: '192.168.1.144', ssh_open: false, esp32_open: true,
                master_api_open: false, protected: false, role: 'child',
                label: 'บอร์ดลูก (พร้อมเชื่อมต่อ)'
            }];
        }""")
        page.locator(".nav-btn[data-tab='overview']").click()
        page.locator("#tab-overview button:has-text('ค้นหาบอร์ดใหม่')").click()
        page.wait_for_timeout(350)

        # Revisit Zones -> must NOT stay stuck on stale empty state!
        page.locator(".nav-btn[data-tab='zones']").click()
        page.wait_for_timeout(150)
        assert "พบบอร์ดลูกในวงแลน 1 ตัว" in page.locator("#zonesContainer").inner_text()

        # Edit child via Overview chip: rename + switch to Static IP
        page.locator(".nav-btn[data-tab='overview']").click()
        page.locator("#ovChildFleetList .board-chip").first.click()
        page.wait_for_timeout(300)
        page.locator("#espCfgNodeName").fill("โซนหอประชุมใหม่")
        page.locator("#espCfgIpMode").select_option("static")
        page.locator("#espCfgStaticIp").fill("192.168.1.201")
        page.locator("#tab-child-edit button:has-text('ตรวจ IP และบันทึกการตั้งค่าทั้งหมด')").click()
        page.wait_for_timeout(300)

        # #espInspectIp must update to the new Static IP immediately
        assert page.locator("#espInspectIp").input_value() == "192.168.1.201"
        # Overview fleet card must immediately reflect the new name and IP
        page.locator(".nav-btn[data-tab='overview']").click()
        page.wait_for_timeout(150)
        fleet_text = page.locator("#ovChildFleetList").inner_text()
        assert "โซนหอประชุมใหม่" in fleet_text
        assert "192.168.1.201" in fleet_text

        browser.close()
    assert page_errors == []


def test_desktop_master_online_uses_direct_8081_for_unattached_lan_child():
    """Regression: When Master IS online, editing a LAN child that is NOT online on this Master
    must use direct LAN :8081 (esp32_direct_config) instead of failing with Master HTTP 503.
    """
    scenario = {
        "master_online": True,
        "master_nodes": [
            {
                "node_id": "esp32-zone-1",
                "name": "โซน 1 ออนไลน์",
                "ip": "192.168.1.144",
                "online": True,
                "relay_state": 0,
                "volume": 80,
                "fw_version": "3.2.0",
            }
        ],
        "lan_boards": [
            {
                "ip": "192.168.1.142",
                "ssh_open": True,
                "esp32_open": False,
                "master_api_open": True,
                "protected": False,
                "role": "master",
                "label": "บอร์ดแม่ (พร้อมใช้งาน)",
            },
            {
                "ip": "192.168.1.145",
                "ssh_open": False,
                "esp32_open": True,
                "master_api_open": False,
                "protected": False,
                "role": "child",
                "label": "บอร์ดลูก (พร้อมเชื่อมต่อ)",
            },
        ],
        "esp32_info_by_ip": {
            "192.168.1.145": {
                "node_id": "esp32-zone-2",
                "name": "โซน 2 ยังไม่เกาะแม่นี้",
                "oled_label": "Z2",
                "wifi_ssid": "PTC_WiFi_24",
                "ip": "192.168.1.145",
                "ip_mode": "dhcp",
                "static_ip": "",
                "gateway": "192.168.1.1",
                "subnet": "255.255.255.0",
                "mac": "11:22:33:44:55:66",
                "master_host": "192.168.1.99",
                "master_port": 8000,
                "ws_connected": False,
                "state": "STANDBY",
                "relay_on": False,
                "volume": 80,
                "rssi": -60,
                "free_heap_kb": 175,
                "fw_version": "3.2.0",
            }
        },
    }
    page_errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1366, "height": 860})
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.add_init_script(_tauri_mock_script(scenario))
        page.goto(DESKTOP_HTML.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(400)

        # Scan so both Master (192.168.1.142) and unattached LAN child (192.168.1.145) are discovered
        page.locator("#tab-overview button:has-text('ค้นหาบอร์ดใหม่')").click()
        page.wait_for_timeout(400)

        # Click the unattached LAN child chip on Overview
        page.locator("#ovChildFleetList .board-chip:has-text('โซน 2 ยังไม่เกาะแม่นี้')").click()
        page.wait_for_timeout(300)

        # Transport badge must indicate Direct LAN :8081, NOT Master!
        badge_text = page.locator("#espCfgTransportBadge").inner_text()
        assert "ยิงตรงวงแลน พอร์ต 8081" in badge_text, f"Expected direct 8081 badge, got: {badge_text}"

        # Save -> must call esp32_direct_config, NOT esp32_update_config
        page.locator("#espCfgMasterHost").fill("192.168.1.142")
        page.locator("#tab-child-edit button:has-text('ตรวจ IP และบันทึกการตั้งค่าทั้งหมด')").click()
        page.wait_for_timeout(300)

        invokes = page.evaluate(
            "() => window.__TEST_INVOKES__.filter(x => x.cmd === 'run_bridge_job' && (x.args.op === 'esp32_direct_config' || x.args.op === 'esp32_update_config'))"
        )
        assert len(invokes) == 1 and invokes[0]["args"]["op"] == "esp32_direct_config", f"Unexpected invokes: {invokes}"
        assert invokes[0]["args"]["params"]["ip"] == "192.168.1.145"
        assert invokes[0]["args"]["params"]["master_host"] == "192.168.1.142"

        # Now switch selector to esp32-zone-1 (which IS online on Master) -> badge must switch to Master!
        page.locator("#espEditSelect").select_option("esp32-zone-1")
        page.wait_for_timeout(250)
        badge_text2 = page.locator("#espCfgTransportBadge").inner_text()
        assert "ผ่านบอร์ดแม่" in badge_text2, f"Expected Master transport badge, got: {badge_text2}"

        browser.close()
    assert page_errors == []


def test_desktop_index_js_has_valid_syntax():
    html = DESKTOP_HTML.read_text(encoding="utf-8")
    scripts = re.findall(r"<script>([\s\S]*?)</script>", html)
    assert scripts, "No inline <script> found in desktop-rust/dist/index.html"
    # Ensure no unescaped accidental syntax issues in main script via node --check
    import subprocess
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(scripts[-1])
        js_path = tf.name
    try:
        proc = subprocess.run(["node", "--check", js_path], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"JS syntax error:\n{proc.stderr}"
    finally:
        Path(js_path).unlink(missing_ok=True)
