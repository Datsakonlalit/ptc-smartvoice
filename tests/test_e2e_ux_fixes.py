from pathlib import Path
from fastapi.testclient import TestClient

from app.api import main as api_main


def test_login_error_message_is_thai(monkeypatch):
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {
            "admin_username": "admin",
            "admin_password": "secret-password-123",
            "api_key": "k1",
            "node_token": "t1",
            "mode": "master",
            "dispatch_only": True,
        },
    )
    client = TestClient(api_main.app)
    r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert r.status_code == 401
    detail = str(r.json().get("detail", ""))
    assert "Invalid username or password" not in detail
    assert "ชื่อผู้ใช้" in detail or "รหัสผ่าน" in detail


def test_landing_html_handles_esp32_broadcasting_and_pre_warming_states():
    html = Path("static/landing.html").read_text(encoding="utf-8")
    assert "BROADCASTING" in html
    assert "PRE_WARMING" in html


def test_web_history_status_badge_distinguishes_denied_and_locked():
    html = Path("tests/_built/index.html").read_text(encoding="utf-8")
    # getLogStatusBadge must not treat DENIED / LOCKED as broadcast success
    idx = html.index("function getLogStatusBadge")
    snippet = html[idx : idx + 1800]
    assert "DENIED" in snippet
    assert "LOCKED" in snippet


def test_desktop_html_has_no_hardcoded_dev_wifi_and_has_standalone_api_key_support():
    html = Path("desktop-rust/dist/index.html").read_text(encoding="utf-8")
    assert 'value="HOME_WIFI_2.4GHz"' not in html
    assert 'value="192.168.1.143"' not in html
    assert "STORAGE_KEY_API_KEY" in html
    assert "toggleChildStaticFields" in html


def test_esp32_firmware_has_softap_fallback_mode():
    cpp = Path("firmware/esp32c3_pa_node/src/main.cpp").read_text(encoding="utf-8")
    assert "WiFi.softAP" in cpp
    assert "PTC-Speaker-" in cpp
