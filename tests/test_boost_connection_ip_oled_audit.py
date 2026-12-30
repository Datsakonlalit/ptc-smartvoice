"""TDD regression tests for:
1. Removing fake/stale 192.168.1.142 default data from PTC Voice Desktop UI
2. Child-node duplicate IP prevention & runtime detection (NodeHub + API + UI + Firmware)
3. ESP32-C3 OLED displaying IP right from boot / Wi-Fi / Link / Ready
4. Full Desktop UI / Rust bridge functional audit fixes
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.db import database
from app.services.node_hub import NodeHub


REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = REPO_ROOT / "desktop-rust" / "dist" / "index.html"
LIB_RS = REPO_ROOT / "desktop-rust" / "src-tauri" / "src" / "lib.rs"
ESP_MAIN_CPP = REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp"
ESP_OLED_CPP = REPO_ROOT / "firmware" / "esp32c3_pa_node" / "src" / "oled_ui.cpp"


# ---------------------------------------------------------------------------
# 1. No fake / stale 192.168.1.142 default data in Desktop UI
# ---------------------------------------------------------------------------

def test_ui_has_no_hardcoded_fake_board_chip_or_default_ip():
    html = INDEX_HTML.read_text(encoding="utf-8")

    # #boardList must NOT contain a fake hardcoded 192.168.1.142 "พร้อมใช้" chip
    m_board_list = re.search(r'<div class="board-list" id="boardList">(.*?)</div>\s*<div class="form-grid-4">', html, re.S)
    assert m_board_list is not None, "#boardList container not found"
    board_list_inner = m_board_list.group(1)
    assert "192.168.1.142" not in board_list_inner, "Found hardcoded fake 192.168.1.142 chip in #boardList"
    assert "พร้อมใช้" not in board_list_inner, "Found fake 'พร้อมใช้' badge in #boardList"

    # inputHost & masterApiUrl must NOT default to hardcoded 192.168.1.142
    assert 'id="inputHost" class="mono" value="192.168.1.142"' not in html
    assert 'id="masterApiUrl" value="http://192.168.1.142:8000"' not in html
    assert "selectBoard('192.168.1.142')" not in html

    # loadMasterProfiles must NOT fabricate a fake 192.168.1.142 profile
    m_load_prof = re.search(r"function loadMasterProfiles\(\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_load_prof is not None
    assert "192.168.1.142" not in m_load_prof.group(1), "loadMasterProfiles still fabricates 192.168.1.142"

    # getMasterBaseUrl must NOT silently fall back to 192.168.1.142
    m_base_url = re.search(r"function getMasterBaseUrl\(\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_base_url is not None
    assert "192.168.1.142" not in m_base_url.group(1), "getMasterBaseUrl still falls back to 192.168.1.142"

    # Auto-discover must render real LAN scan results into #boardList
    assert "function renderLanBoardList(" in html
    m_auto = re.search(r"async function doAutoDiscoverAndConnect\([^\)]*\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_auto is not None
    assert "renderLanBoardList(" in m_auto.group(1)


# ---------------------------------------------------------------------------
# 2. Child board duplicate IP prevention & detection
# ---------------------------------------------------------------------------

def test_node_hub_detects_and_clears_ip_conflict(tmp_path, monkeypatch):
    db_file = tmp_path / "ip_conflict.db"
    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    database.init_db(db_file)
    hub = NodeHub()

    hub.handle_register("esp32-zone-1", {"name": "Zone 1", "ip": "192.168.1.201", "mac": "AA:BB:CC:00:00:01"})
    hub.handle_register("esp32-zone-2", {"name": "Zone 2", "ip": "192.168.1.201", "mac": "AA:BB:CC:00:00:02"})

    rows = {r["node_id"]: hub.merge_live_node(r) for r in database.list_nodes(db_path=db_file)}
    assert rows["esp32-zone-1"].get("ip_conflict") is True
    assert rows["esp32-zone-2"].get("ip_conflict") is True
    assert "esp32-zone-2" in rows["esp32-zone-1"].get("conflict_ip_nodes", [])
    assert "esp32-zone-1" in rows["esp32-zone-2"].get("conflict_ip_nodes", [])

    # Once zone-2 moves to a unique IP, conflict must clear for BOTH nodes
    hub.handle_heartbeat("esp32-zone-2", {"state": "STANDBY", "relay": 0, "ip": "192.168.1.202"})
    rows_after = {r["node_id"]: hub.merge_live_node(r) for r in database.list_nodes(db_path=db_file)}
    assert not rows_after["esp32-zone-1"].get("ip_conflict")
    assert not rows_after["esp32-zone-2"].get("ip_conflict")


def test_api_node_config_blocks_duplicate_static_ip_with_live_or_master(tmp_path, monkeypatch):
    db_file = tmp_path / "api_ip_conflict.db"
    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    database.init_db(db_file)
    hub = NodeHub()
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )

    hub.handle_register("esp32-zone-1", {"name": "Zone 1", "ip": "192.168.1.201", "mac": "AA:BB:CC:00:00:01"})
    hub.handle_register("esp32-zone-2", {"name": "Zone 2", "ip": "192.168.1.202", "mac": "AA:BB:CC:00:00:02"})
    # Simulate zone-1 changing IP in live telemetry before DB flush
    hub.handle_heartbeat("esp32-zone-1", {"state": "STANDBY", "relay": 0, "ip": "192.168.1.210"})

    client = TestClient(api_main.app)

    # 1) Static IP colliding with zone-1's live telemetry IP -> 409
    r_live = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"ip_mode": "static", "static_ip": "192.168.1.210"},
    )
    assert r_live.status_code == 409

    # 2) Static IP equal to master_host -> 409
    r_master = client.post(
        "/api/nodes/esp32-zone-2/config",
        json={"ip_mode": "static", "static_ip": "192.168.1.100", "master_host": "192.168.1.100"},
    )
    assert r_master.status_code == 409


def test_ui_and_firmware_prevent_and_show_child_ip_conflict():
    html = INDEX_HTML.read_text(encoding="utf-8")
    cpp = ESP_MAIN_CPP.read_text(encoding="utf-8")

    # UI shows IP conflict badge on zone cards / fleet
    assert "n.ip_conflict" in html
    assert "IP ซ้ำ" in html

    # Firmware rejects static_ip equal to masterHost or protected production board
    assert "192.168.100.254" in cpp
    assert "cfg.staticIp == cfg.masterHost" in cpp


# ---------------------------------------------------------------------------
# 3. ESP32-C3 OLED displays IP right from the start (BOOT -> WIFI -> LINK -> READY)
# ---------------------------------------------------------------------------

def test_esp32_oled_shows_ip_from_boot_and_fits_72px_width():
    oled = ESP_OLED_CPP.read_text(encoding="utf-8")
    cpp = ESP_MAIN_CPP.read_text(encoding="utf-8")

    # setup() must pass bootVm.localIp so BOOT screen shows IP/DHCP immediately
    assert "bootVm.localIp" in cpp

    # drawSetupMaster (WS_CONNECT) must display IP prominently even before Master WS connects
    m_master = re.search(r"void OledUI::drawSetupMaster\([^)]*\)\s*\{(.*?)\n\}", oled, re.S)
    assert m_master is not None
    assert "MY IP" in m_master.group(1) or "IP:" in m_master.group(1)

    # drawReadyPage page 0 must display IP with width-safe font (4x6 when len > 14) so 15-char IPv4 never clips on 72px
    m_ready = re.search(r"void OledUI::drawReadyPage\([^)]*\)\s*\{(.*?)\n\}", oled, re.S)
    assert m_ready is not None
    assert "strlen(" in m_ready.group(1)


# ---------------------------------------------------------------------------
# 4. Full Desktop UI & Rust bridge functional audit
# ---------------------------------------------------------------------------

def test_all_html_event_handlers_are_defined_and_locks_match_ops():
    html = INDEX_HTML.read_text(encoding="utf-8")
    rs = LIB_RS.read_text(encoding="utf-8")

    # Every inline onclick/onchange/oninput function call must be defined
    called_exprs = re.findall(r'on(?:click|change|input)="([^"]+)"', html)
    fn_names: set[str] = set()
    for expr in called_exprs:
        for m in re.finditer(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", expr):
            name = m.group(1)
            if name not in ("if", "this", "event", "confirm", "alert", "String", "Number"):
                fn_names.add(name)
    defined_fns = set(re.findall(r"(?:async\s+)?function\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", html))
    missing = sorted(fn_names - defined_fns)
    assert not missing, f"Undefined JS functions referenced in HTML: {missing}"

    # Storage quick-tile must not double-call doLoadMasterStorage()
    assert "switchTab('storage'); doLoadMasterStorage();" not in html

    # Backup/restore bundle ops must be covered by exclusive locks in both JS and Rust
    assert "ssh_backup_master_bundle" in re.search(r"EXCLUSIVE_JOB_GROUPS\s*=\s*\{(.*?)\};", html, re.S).group(1)
    assert "ssh_restore_master_bundle" in re.search(r"EXCLUSIVE_JOB_GROUPS\s*=\s*\{(.*?)\};", html, re.S).group(1)
    m_rust_lock = re.search(r"fn exclusive_lock_key\([^)]*\).*?\{(.*?)\n\}", rs, re.S)
    assert m_rust_lock is not None
    assert '"ssh_backup_master_bundle"' in m_rust_lock.group(1)
    assert '"ssh_restore_master_bundle"' in m_rust_lock.group(1)


def test_upgrade_migration_clears_stale_legacy_host_and_fixes_audit_gaps():
    html = INDEX_HTML.read_text(encoding="utf-8")
    cpp = ESP_MAIN_CPP.read_text(encoding="utf-8")

    # 1) loadMasterProfiles must also purge STORAGE_KEY_HOST when legacy master-default is dropped
    m_load_prof = re.search(r"function loadMasterProfiles\(\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_load_prof is not None
    assert "STORAGE_KEY_HOST" in m_load_prof.group(1), (
        "loadMasterProfiles must clear stale STORAGE_KEY_HOST when purging legacy master-default"
    )

    # 2) doEmergencyDirectRepoint must pass allowConcurrentSameOp: true for parallel multi-board repoint
    m_repoint = re.search(r"async function doEmergencyDirectRepoint\(\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_repoint is not None
    assert "allowConcurrentSameOp: true" in m_repoint.group(1)

    # 3) Overview fleet chip must not double-call doFetchNodes(false) after switchTab('zones')
    assert "switchTab('zones'); doFetchNodes(false);" not in html

    # 4) doSwitchToNewMaster must block protected production IP 192.168.100.254
    m_switch = re.search(r"function doSwitchToNewMaster\(\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_switch is not None
    assert "192.168.100.254" in m_switch.group(1)

    # 5) runJob must guard missing master host/base_url before firing SSH/HTTP calls
    m_runjob = re.search(r"async function runJob\([^)]*\)\s*\{(.*?)\n  \}", html, re.S)
    assert m_runjob is not None
    assert "ยังไม่ได้เชื่อมต่อบอร์ดแม่" in m_runjob.group(1)

    # 6) ESP32-C3 SoftAP OLED shows 192.168.4.1 and /api/info returns static_ip/gateway/subnet
    m_oled_ref = re.search(r"void refreshOled\([^)]*\)\s*\{(.*?)\n\}", cpp, re.S)
    assert m_oled_ref is not None
    assert "softApActive" in m_oled_ref.group(1)
    assert 'out["static_ip"]' in cpp
    assert "d.static_ip" in html


def test_api_batch_config_blocks_static_ip_for_multiple_nodes(tmp_path, monkeypatch):
    db_file = tmp_path / "batch_ip_conflict.db"
    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    database.init_db(db_file)
    hub = NodeHub()
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {"api_key": "", "node_token": "test-tok", "mode": "master", "dispatch_only": True},
    )

    client = TestClient(api_main.app)
    r = client.post(
        "/api/nodes/batch-config",
        json={
            "node_ids": ["esp32-zone-1", "esp32-zone-2"],
            "ip_mode": "static",
            "static_ip": "192.168.1.205",
        },
    )
    assert r.status_code == 409
