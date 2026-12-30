"""Full-system Linux board simulation E2E test using Chrome DevTools / Playwright.

Simulates real Orange Pi PC Plus board behavior (gpio-ctrl / sysfs, ALSA card0, 3.5mm jack,
and hardware fault injection) to verify the UI NEVER fabricates success when hardware fails.
"""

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
from app.hardware import gpio_relay, hardware_monitor

SCREENSHOT_DIR = ROOT_DIR / "test_screenshots"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_full_board_e2e() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_db = Path(tmpdir) / "full_board_e2e.db"
        orig_db = config.DB_PATH
        orig_sim = config.SIMULATION
        config.DB_PATH = tmp_db
        database.init_db(tmp_db)

        from app.audio import preset_pregen
        async def _noop_reconcile(*a, **kw):
            return None
        preset_pregen.reconcile_presets_on_startup = _noop_reconcile

        # Simulated physical Orange Pi board registers
        board_hw = {
            "pa20_val": 0,
            "gpio_ctrl_ok": True,
            "alsa_ready": True,
            "jack_connected": True,
            "ffmpeg_ok": True,
        }

        relay = gpio_relay.get_relay()
        relay.set_pin_profile("PA20")

        # Simulate Linux board mode (config.SIMULATION = False) with virtual gpio-ctrl
        config.SIMULATION = False
        relay._use_gpio_ctrl = True

        def fake_run_gpio_ctrl(*args: str):
            if not board_hw["gpio_ctrl_ok"]:
                return {"ok": False, "error": "sudo: gpio-ctrl hardware timeout"}
            if args == ("pa20", "on"):
                board_hw["pa20_val"] = 1
            elif args == ("pa20", "off"):
                board_hw["pa20_val"] = 0
            return {
                "ok": True,
                "pin": "PA20",
                "physical_pin": 37,
                "mode": "OUT",
                "value": board_hw["pa20_val"],
                "state": "ON" if board_hw["pa20_val"] == 1 else "OFF",
                "driver": "gpio-ctrl",
                "pa12_pressed": False,
            }

        orig_run_gpio_ctrl = relay._run_gpio_ctrl
        relay._run_gpio_ctrl = fake_run_gpio_ctrl

        mon = hardware_monitor.get_hardware_monitor()
        mon.simulation = False

        def fake_soundcard(force_refresh: bool = False):
            return {
                "ready": board_hw["alsa_ready"],
                "card": "card0 (Allwinner H3 Analog Audio Codec)",
                "busy": False,
                "detail": "การ์ดเสียงพร้อมใช้งาน (ALSA card0)" if board_hw["alsa_ready"] else "ไม่พบการ์ดเสียง ALSA card0",
            }

        def fake_jack(force_refresh: bool = False):
            if not board_hw["alsa_ready"]:
                return {"connected": False, "detail": "ไม่พบการ์ดเสียง ALSA card0 — ไม่สามารถยืนยันสายลำโพงได้"}
            return {
                "connected": board_hw["jack_connected"],
                "detail": "สายลำโพง 3.5mm เชื่อมต่อปกติ" if board_hw["jack_connected"] else "สายลำโพง 3.5mm หลุด",
            }

        orig_sc = mon.get_soundcard_status
        orig_jk = mon.get_speaker_jack_status
        mon.get_soundcard_status = fake_soundcard
        mon.get_speaker_jack_status = fake_jack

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
                page.wait_for_timeout(1200)  # wait for 1Hz WebSocket telemetry

                # 1. Settings -> Power Category: Normal connected board, turn ON PA20
                page.click("#nav-tab-settings")
                page.wait_for_selector("#speakerVisualStage")
                page.wait_for_timeout(1100)
                assert page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-jack-ok')")

                page.click("#btnTogglePower")
                page.wait_for_selector("#relayModalOverlay.active")
                page.click("#relayModalOverlay button[onclick='confirmRelayToggle()']")
                page.wait_for_timeout(1200)
                assert board_hw["pa20_val"] == 1, "Physical PA20 register must be 1"
                assert "ไฟติดจริง" in page.locator("#settingsRelayReadbackBadge").inner_text()
                assert page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-on')")

                # Run 5-point self check
                page.click("#btnSelfCheck")
                page.wait_for_selector("#hwTestResultBox", state="visible")
                page.wait_for_timeout(300)
                self_check_txt = page.locator("#hwTestResultBox").inner_text()
                assert "PA20" in self_check_txt, f"Self-check should report active pin PA20: {self_check_txt}"
                page.screenshot(path=str(SCREENSHOT_DIR / "full_board_on.png"))

                # 2. Simulate 3.5mm jack unplugged -> WebSocket 1Hz must update SVG to missing-jack warning
                board_hw["jack_connected"] = False
                page.wait_for_timeout(1400)
                assert page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-jack-missing')")
                assert "ไม่ได้เสียบสาย" in page.locator("#speakerVisualWireBadge").inner_text()
                page.screenshot(path=str(SCREENSHOT_DIR / "full_board_jack_missing.png"))
                board_hw["jack_connected"] = True

                # 3. Simulate GPIO hardware failure -> clicking OFF must NOT fake success!
                board_hw["gpio_ctrl_ok"] = False
                page.click("#btnTogglePower")
                page.wait_for_selector("#relayModalOverlay.active")
                page.click("#relayModalOverlay button[onclick='confirmRelayToggle()']")
                page.wait_for_timeout(1200)
                assert page.locator("#speakerVisualStage").evaluate("el => el.classList.contains('is-error')")
                assert "ฮาร์ดแวร์ผิดพลาด" in page.locator("#settingsRelayBadge").inner_text()
                assert "ไม่สำเร็จ" in page.locator("#settingsRelayReadbackBadge").inner_text()
                page.screenshot(path=str(SCREENSHOT_DIR / "full_board_hw_error.png"))

                # Recover hardware and turn OFF cleanly
                board_hw["gpio_ctrl_ok"] = True
                page.wait_for_timeout(1200)
                if page.locator("#settingsRelayBadge").inner_text() == "เปิดไฟอยู่":
                    page.click("#btnTogglePower")
                    page.wait_for_selector("#relayModalOverlay.active")
                    page.click("#relayModalOverlay button[onclick='confirmRelayToggle()']")
                    page.wait_for_timeout(500)

                # 4. Full-system tab navigation check (Calendar, Studio, Presets, Holidays, History)
                for tab_id in ["#nav-tab-calendar", "#nav-tab-studio", "#nav-tab-presets", "#tab-nav-holidays", "#nav-tab-history"]:
                    page.click(tab_id)
                    page.wait_for_timeout(200)
                    assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=3)
            relay._run_gpio_ctrl = orig_run_gpio_ctrl
            mon.get_soundcard_status = orig_sc
            mon.get_speaker_jack_status = orig_jk
            mon.simulation = orig_sim
            config.SIMULATION = orig_sim
            config.DB_PATH = orig_db

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        print("FULL BOARD SIMULATION E2E PASSED: 0 console errors, 0 overflows, hardware verification & fault detection verified.")


if __name__ == "__main__":
    run_full_board_e2e()
