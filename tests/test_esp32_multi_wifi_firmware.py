"""TDD Suite for ESP32-C3 Multi-Wi-Fi Roaming (4 slots) + AUTO/MANUAL Pinning Control."""

from __future__ import annotations

from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
MAIN_CPP = ROOT_DIR / "firmware" / "esp32c3_pa_node" / "src" / "main.cpp"


def test_esp32_firmware_has_4_wifi_slots_nvs_persistence_and_mode_control() -> None:
    src = MAIN_CPP.read_text(encoding="utf-8")

    # 1. Multi-Wi-Fi profile struct & NVS persistence keys
    assert "kMaxWifiProfiles" in src and "WifiProfile" in src
    assert '"wifi_mode"' in src and '"pref_ssid"' in src
    assert '"w0_s"' in src or '"w%u_s"' in src or '"w%d_s"' in src

    # 2. Host sanitization (strips http://, path, :port) and WPA2 password check
    assert "sanitizeMasterHost" in src, "Firmware must sanitize master_host to strip accidental :port/scheme"

    # 3. Mode-aware Wi-Fi selection: auto (strongest known RSSI) + manual (preferred_ssid with 3-attempt fallback)
    assert 'cfg.wifiMode == "manual"' in src
    assert "cfg.preferredSsid" in src
    assert "wifiRetryCount" in src

    # 4. Live remote switching via WebSocket, HTTP /api/config, and Serial JSON
    assert 'strcmp(cmd, "set_wifi_mode") == 0' in src, "WebSocket handler must support cmd=set_wifi_mode"
    assert '"set_wifi_mode"' in src
    assert "wifi_profiles" in src

    # 5. Telemetry exposes wifi_mode, preferred_ssid, active_ssid, wifi_profiles WITHOUT exposing passwords
    info_idx = src.find('doc["wifi_mode"]')
    assert info_idx != -1, "/api/info & get_info must report wifi_mode"
    assert 'doc["preferred_ssid"]' in src
    assert 'doc["active_ssid"]' in src
    assert 'pObj["has_pass"]' in src
    # Must never serialize actual password inside appendWifiProfilesSummary
    summary_idx = src.find("void appendWifiProfilesSummary")
    assert summary_idx != -1
    summary_block = src[summary_idx : summary_idx + 700]
    assert 'pObj["pass"]' not in summary_block and 'doc["wifi_pass"]' not in summary_block
