"""Real Chrome DevTools / Playwright E2E test for Settings Power vs System categories & live relay control."""

from __future__ import annotations

from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
import uvicorn

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core import config
from app.db import database

SCREENSHOT_DIR = ROOT_DIR / "test_screenshots"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_e2e() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_db = Path(tmpdir) / "settings_power_e2e.db"
        orig_db = config.DB_PATH
        config.DB_PATH = tmp_db
        database.init_db(tmp_db)

        from app.audio import preset_pregen
        async def _noop_reconcile(*a, **kw):
            return None
        preset_pregen.reconcile_presets_on_startup = _noop_reconcile

        from app.api.main import app

        port = find_free_port()
        server_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(server_config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        base_url = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.2)

        console_errors: list[str] = []
        page_errors: list[str] = []

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1366, "height": 768})
                page = context.new_page()

                cdp = context.new_cdp_session(page)
                cdp.send("Runtime.enable")
                cdp.send("Log.enable")

                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(base_url, wait_until="networkidle")
                page.wait_for_timeout(400)

                # 1. Open Settings -> default Power category visible, System category hidden
                page.click("#nav-tab-settings")
                page.wait_for_selector("#settingsCategoryTabs")
                page.wait_for_timeout(200)
                assert page.locator("#settingsRelayCard").is_visible()
                assert page.locator("#settingsPowerConfigCard").is_visible()
                assert not page.locator("#settingsSystemConfigCard").is_visible()
                assert "PA20" in page.locator("#settingsRelayPinBadge").inner_text()

                # 2. Select Auto-Off 5 min -> Click Turn ON Power -> Confirm Modal -> Verify Readback ON
                page.select_option("#settingManualAutoOffSeconds", "300")
                page.click("#btnTogglePower")
                page.wait_for_selector("#relayModalOverlay.active")
                page.click("#relayModalOverlay button[onclick='confirmRelayToggle()']")
                page.wait_for_timeout(400)

                assert "เปิดไฟอยู่" in page.locator("#settingsRelayBadge").inner_text()
                rb_text = page.locator("#settingsRelayReadbackBadge").inner_text()
                assert "ไฟติดจริง" in rb_text and "PA20" in rb_text, f"Unexpected readback: {rb_text}"
                assert page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-on')")
                assert "ลำโพงเปิดทำงาน" in page.locator("#speakerVisualStateLabel").inner_text()
                assert page.locator("#settingsAutoOffCountdown").is_visible()
                page.screenshot(path=str(SCREENSHOT_DIR / "e2e_settings_power_on.png"))

                # 3. Click Turn OFF Power -> Confirm Modal -> Verify Readback OFF
                page.click("#btnTogglePower")
                page.wait_for_selector("#relayModalOverlay.active")
                page.click("#relayModalOverlay button[onclick='confirmRelayToggle()']")
                page.wait_for_timeout(400)
                assert "ปิดไฟอยู่" in page.locator("#settingsRelayBadge").inner_text()
                assert "ไฟดับอยู่" in page.locator("#settingsRelayReadbackBadge").inner_text()
                assert not page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-on')")
                assert "ลำโพงปิดอยู่" in page.locator("#speakerVisualStateLabel").inner_text()

                # 4. Change GPIO pin to PA6 & Prewarm 30s -> Save -> Verify persisted
                page.select_option("#settingRelayPin", "PA6")
                page.select_option("#settingPrewarmSeconds", "30")
                page.click("#btnSavePowerSettings")
                page.wait_for_timeout(400)
                assert "PA6" in page.locator("#settingsRelayPinBadge").inner_text()

                # Restore PA20 default
                page.select_option("#settingRelayPin", "PA20")
                page.click("#btnSavePowerSettings")
                page.wait_for_timeout(300)

                # 5. Switch to System category -> verify Power cards hidden, System cards visible
                page.click("#btnSettingsCatSystem")
                page.wait_for_timeout(200)
                assert not page.locator("#settingsRelayCard").is_visible()
                assert page.locator("#settingsMasterPauseCard").is_visible()
                assert page.locator("#settingsSystemConfigCard").is_visible()
                assert page.locator("#settingsFactoryResetCard").is_visible()
                page.screenshot(path=str(SCREENSHOT_DIR / "e2e_settings_system_cat.png"))

                # 6. Mobile (360x780) check on Power & System categories
                page.set_viewport_size({"width": 360, "height": 780})
                page.click("#btnSettingsCatPower")
                page.wait_for_timeout(200)
                assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                page.screenshot(path=str(SCREENSHOT_DIR / "e2e_mobile_settings_power.png"))

                page.click("#btnSettingsCatSystem")
                page.wait_for_timeout(200)
                assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                page.screenshot(path=str(SCREENSHOT_DIR / "e2e_mobile_settings_system.png"))

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=3)
            config.DB_PATH = orig_db

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        print("E2E SETTINGS POWER & SYSTEM PASSED: 0 console errors, 0 overflows, all controls verified.")


if __name__ == "__main__":
    run_e2e()
