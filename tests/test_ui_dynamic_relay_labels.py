from __future__ import annotations

from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
import uvicorn

from app.core import config
from app.db import database


HTML_PATH = Path(__file__).resolve().parent.parent / "tests" / "_built" / "index.html"


def test_dynamic_relay_pin_helpers_and_api_present():
    html = HTML_PATH.read_text(encoding="utf-8")
    assert "loadGpioProfiles" in html
    assert "getRelayPinMeta" in html
    assert "updateRelayPinLabels" in html
    assert "gpioProfilesMap" in html
    assert "/api/system/gpio-profiles" in html
    assert 'onchange="updateRelayPinLabels(this.value)"' in html


def test_hardcoded_pa6_relay_labels_and_ternary_removed():
    html = HTML_PATH.read_text(encoding="utf-8")
    forbidden_snippets = [
        "ทดสอบรีเลย์ PA6 (3 วิ)",
        "ทดสอบรีเลย์ PA6 สำเร็จ",
        "ทดสอบรีเลย์ PA6 ล้มเหลว",
        "เปิดรีเลย์ PA6 และส่งสัญญาณ",
        "รีเลย์ PA6 ทำงาน",
        "รีเลย์ PA6 ตัดกลับสถานะปกติ",
        "เปิดรีเลย์ PA6)",
        's.relay_pin === "PA6" ? 7 : 37',
        'pinName === "PA6" ? 7 : 37',
    ]
    for snippet in forbidden_snippets:
        assert snippet not in html, f"Found hardcoded PA6 snippet: {snippet}"


def test_inline_scripts_valid_js_syntax(tmp_path):
    node = shutil.which("node")
    if not node:
        return
    html = HTML_PATH.read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.DOTALL)
    assert scripts, "Expected at least one inline <script> block"
    for idx, script in enumerate(scripts):
        js_file = tmp_path / f"inline_{idx}.js"
        js_file.write_text(script, encoding="utf-8")
        proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS syntax error in inline script #{idx}: {proc.stderr}"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_browser_dynamic_gpio_profile_options_and_relay_labels():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_db = Path(tmpdir) / "ui_dynamic_relay.db"
        orig_db = config.DB_PATH
        config.DB_PATH = tmp_db
        database.init_db(tmp_db)

        from app.audio import preset_pregen
        orig_reconcile = preset_pregen.reconcile_presets_on_startup

        async def _noop_reconcile(*a, **kw):
            return None

        preset_pregen.reconcile_presets_on_startup = _noop_reconcile

        from app.api.main import app

        port = _find_free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        base_url = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.15)

        console_errors: list[str] = []
        page_errors: list[str] = []

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1366, "height": 768})
                page = context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(base_url, wait_until="networkidle")
                page.click("#nav-tab-settings")
                page.wait_for_selector("#settingRelayPin")
                page.wait_for_function(
                    "() => document.querySelectorAll('#settingRelayPin option').length === 22"
                )

                options = page.eval_on_selector_all(
                    "#settingRelayPin option",
                    "els => els.map(e => ({ value: e.value, text: e.textContent }))",
                )
                values = [o["value"] for o in options]
                assert len(values) == 22
                for reserved in ("PA12", "PA11", "PA7", "PA4", "PA5"):
                    assert reserved not in values

                text_by_val = {o["value"]: o["text"] for o in options}
                assert "ค่าเริ่มต้น" in text_by_val["PA20"]
                assert "Pin 37" in text_by_val["PA20"]
                assert "ช่องสำรอง" in text_by_val["PA6"]
                assert "Pin 7" in text_by_val["PA6"]

                # Default PA20 labels
                assert page.locator("#settingsRelayPinBadge").inner_text().strip() == "PA20 • Pin 37"
                assert page.locator("#speakerVisualPinLabel").inner_text().strip() == "รีเลย์ PA20"
                assert page.locator("#hwRelayCardTitle").inner_text().strip() == "รีเลย์ไฟ (PA20)"
                assert "ทดสอบรีเลย์ PA20 (3 วิ)" in page.locator("#btnTestRelay").inner_text()

                # Change select to PA18 (Pin 28) -> labels update immediately
                page.select_option("#settingRelayPin", "PA18")
                page.wait_for_timeout(100)
                assert page.locator("#settingsRelayPinBadge").inner_text().strip() == "PA18 • Pin 28"
                assert page.locator("#speakerVisualPinLabel").inner_text().strip() == "รีเลย์ PA18"
                assert page.locator("#hwRelayCardTitle").inner_text().strip() == "รีเลย์ไฟ (PA18)"
                assert "ทดสอบรีเลย์ PA18 (3 วิ)" in page.locator("#btnTestRelay").inner_text()

                # Save and reload -> persisted PA18 labels remain dynamic
                page.click("#btnSavePowerSettings")
                page.wait_for_timeout(300)
                page.reload(wait_until="networkidle")
                page.click("#nav-tab-settings")
                page.wait_for_function(
                    "() => document.querySelectorAll('#settingRelayPin option').length === 22"
                )
                assert page.locator("#settingRelayPin").input_value() == "PA18"
                assert page.locator("#settingsRelayPinBadge").inner_text().strip() == "PA18 • Pin 28"
                assert page.locator("#speakerVisualPinLabel").inner_text().strip() == "รีเลย์ PA18"
                assert page.locator("#hwRelayCardTitle").inner_text().strip() == "รีเลย์ไฟ (PA18)"
                assert "ทดสอบรีเลย์ PA18 (3 วิ)" in page.locator("#btnTestRelay").inner_text()

                # Restore PA20
                page.select_option("#settingRelayPin", "PA20")
                page.click("#btnSavePowerSettings")
                page.wait_for_timeout(200)

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=3)
            config.DB_PATH = orig_db
            preset_pregen.reconcile_presets_on_startup = orig_reconcile

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
