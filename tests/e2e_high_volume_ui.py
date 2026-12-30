"""End-to-end UI/UX verification for high-volume data using Playwright + Chrome DevTools Protocol."""

from __future__ import annotations

from datetime import datetime, timedelta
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


def seed_high_volume_db(db_path: Path, dummy_wav: Path) -> None:
    database.init_db(db_path)
    now = datetime.now()

    # Seed 60 presets: 40 TTS (35 enabled, 5 disabled) + 20 audio files (18 enabled, 2 disabled)
    for i in range(1, 61):
        is_audio = 1 if i > 40 else 0
        is_enabled = 0 if (i in (36, 37, 38, 39, 40, 59, 60)) else 1
        title = (
            f"ไฟล์เสียงประกาศชุดที่ {i:02d}"
            if is_audio
            else f"ข้อความประกาศมาตรฐานชุดที่ {i:02d}"
        )
        text = (
            f"[ไฟล์เสียงอัปโหลด: audio_{i:02d}.wav]"
            if is_audio
            else f"ขอความร่วมมือนักเรียนและบุคลากรเตรียมความพร้อมสำหรับกิจกรรมประจำวันรายการที่ {i:02d}"
        )
        pid = database.create_preset(
            title=title,
            text=text,
            voice="female",
            speed=1.20,
            audio_path=str(dummy_wav) if is_audio else None,
            is_audio_file=is_audio,
            duration=18.5 if is_audio else 0.0,
            db_path=db_path,
        )
        if not is_enabled:
            conn = database.get_db_connection(db_path)
            conn.execute("UPDATE presets SET is_enabled = 0 WHERE id = ?", (pid,))
            conn.commit()
            conn.close()

    # Seed 55 audit logs across today, 7 days, and 20 days ago, mixing success & error
    conn = database.get_db_connection(db_path)
    for i in range(1, 56):
        days_ago = 0 if i <= 20 else (3 if i <= 40 else 15)
        ts = (now - timedelta(days=days_ago, minutes=i * 5)).isoformat()
        is_err = (i % 7 == 0)
        status = "ERROR" if is_err else "SUCCESS"
        action = "BROADCAST_FAILED" if is_err else "BROADCAST_COMPLETE"
        details = (
            f"ประกาศล้มเหลว: ทดสอบข้อผิดพลาดลำดับที่ {i:02d}"
            if is_err
            else f"ประกาศสำเร็จเรียบร้อย: ข้อความทดสอบลำดับที่ {i:02d}"
        )
        conn.execute(
            """
            INSERT INTO audit_logs (timestamp, actor, action, status, details)
            VALUES (?, 'system', ?, ?, ?)
            """,
            (ts, action, status, details),
        )

    conn.commit()
    conn.close()


def run_e2e() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp_db = Path(tmpdir) / "hv_test.db"
        dummy_wav = Path(tmpdir) / "dummy_preset.wav"
        import wave
        with wave.open(str(dummy_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(b"\x00\x00" * 4410)

        config.DB_PATH = tmp_db
        seed_high_volume_db(tmp_db, dummy_wav)

        # Prevent background Edge-TTS network calls during UI E2E run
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

                # Attach Chrome DevTools Protocol (CDP) session
                cdp = context.new_cdp_session(page)
                cdp.send("Runtime.enable")
                cdp.send("Log.enable")

                failed_urls: list[str] = []
                page.on(
                    "response",
                    lambda res: failed_urls.append(f"{res.status} {res.url}")
                    if res.status >= 400
                    else None,
                )
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(base_url, wait_until="networkidle")
                page.wait_for_timeout(600)

                # 1. Studio tab: verify Quick Chips <= 3 + Picker button + 1-row toolbar
                page.click("#nav-tab-studio")
                page.wait_for_selector("#btnOpenStudioPresetPicker")
                chip_count = page.locator("#studioPresetChipsContainer .studio-chip").count()
                assert chip_count == 3, f"Expected 3 quick chips, got {chip_count}"

                toolbar_box = page.locator("#studioPresetChipsContainer").bounding_box()
                right_box = page.locator(".studio-toolbar-right").bounding_box()
                assert toolbar_box and toolbar_box["height"] <= 46, (
                    f"Studio preset bar too tall: {toolbar_box}"
                )
                assert right_box and abs(toolbar_box["y"] - right_box["y"]) <= 8, (
                    f"Studio toolbar right wrapped to next line: left={toolbar_box}, right={right_box}"
                )
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_studio_desktop.png"))

                # Open Picker via real click, verify #ID badge + search by #ID, filter audio, select item
                page.click("#btnOpenStudioPresetPicker")
                page.wait_for_selector("#studioPresetPickerPopover.open")
                first_picker_title = page.locator("#studioPickerList .studio-picker-item-title >> nth=0").inner_text()
                assert first_picker_title.startswith("#"), f"Expected #ID prefix in picker title, got: {first_picker_title}"
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_studio_picker_open.png"))

                page.fill("#studioPickerSearchInput", "#48")
                page.wait_for_timeout(150)
                id_search_cnt = page.locator("#studioPickerList .studio-picker-item").count()
                assert id_search_cnt >= 1, "Expected search by #ID to match preset"
                page.fill("#studioPickerSearchInput", "")

                page.click("#studioPickerTab_audio")
                page.fill("#studioPickerSearchInput", "ชุดที่ 45")
                page.wait_for_timeout(150)
                items_count = page.locator("#studioPickerList .studio-picker-item").count()
                assert items_count == 1, f"Expected 1 filtered audio item, got {items_count}"

                page.click("#studioPickerList .studio-picker-item >> nth=0")
                page.wait_for_timeout(200)
                assert not page.locator("#studioPresetPickerPopover").evaluate(
                    "el => el.classList.contains('open')"
                ), "Popover should close after selection"
                title_val = page.input_value("#schedTitleInput")
                assert "45" in title_val, f"Expected preset 45 applied, got {title_val}"

                # Click clear button and verify both text and title (and audio mode) are cleared
                page.click("button[onclick='clearStudioText()']")
                page.wait_for_timeout(150)
                assert page.input_value("#schedTitleInput") == "", "Expected schedTitleInput cleared"
                assert page.input_value("#studioTextMessage") == "", "Expected studioTextMessage cleared"

                # 2. Presets tab: verify 24 initial cards, Show More, Compact List, Filter TTS
                page.click("#nav-tab-presets")
                page.wait_for_selector("#presetsGridContainer .preset-card", timeout=5000)
                initial_cards = page.locator("#presetsGridContainer .preset-card").count()
                assert initial_cards == 24, f"Expected 24 initial preset cards, got {initial_cards}"

                page.click("#btnShowMorePresets")
                page.wait_for_timeout(150)
                after_more_cards = page.locator("#presetsGridContainer .preset-card").count()
                assert after_more_cards == 48, f"Expected 48 cards after Show More, got {after_more_cards}"

                page.click("#btnPresetViewList")
                page.wait_for_timeout(150)
                assert page.locator("#presetsGridContainer").evaluate(
                    "el => el.classList.contains('compact-list')"
                ), "Compact list class not applied"
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_presets_compact_list.png"))

                page.click("#presetFilterPill_tts")
                page.wait_for_timeout(150)
                tts_badge = page.locator("#presetCountBadge").inner_text()
                assert "43" in tts_badge, f"Expected 43 TTS presets (3 default + 40 seeded), got {tts_badge}"

                # 3. History tab: verify 20 rows/page, Next page, Status filter reset to page 1
                page.click("#nav-tab-history")
                page.wait_for_selector("#historyPaginationBar")
                page.wait_for_timeout(300)
                page1_rows = page.locator("#historyTableBody tr.history-row").count()
                assert page1_rows == 20, f"Expected 20 history rows on page 1, got {page1_rows}"

                page.click("#btnHistoryNext")
                page.wait_for_timeout(150)
                pag_text = page.locator("#historyPaginationBar").inner_text()
                assert "หน้า 2 / 3" in pag_text, f"Expected page 2 / 3, got {pag_text}"
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_history_page2.png"))

                page.click("#historyFilterPill_error")
                page.wait_for_timeout(150)
                err_rows = page.locator("#historyTableBody tr.history-row").count()
                assert err_rows > 0 and err_rows <= 20, f"Unexpected error rows count: {err_rows}"
                assert "หน้า 1 /" in page.locator("#historyPaginationBar").inner_text()

                # Desktop horizontal overflow check
                desktop_overflow = page.evaluate(
                    "document.documentElement.scrollWidth > window.innerWidth"
                )
                assert not desktop_overflow, "Desktop horizontal overflow detected!"

                # 4. Small Mobile viewport (360x780): test every major tab + element-level bounds
                page.set_viewport_size({"width": 360, "height": 780})
                page.click("#bnav-tab-studio")
                page.wait_for_timeout(200)

                # Open picker bottom sheet & select audio preset to verify #studioAudioFileBanner fits 360px
                page.click("#btnOpenStudioPresetPicker")
                page.wait_for_selector("#studioPresetPickerPopover.open")
                page.wait_for_timeout(150)
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_studio_picker_mobile.png"))

                page.click("#studioPickerTab_audio")
                page.fill("#studioPickerSearchInput", "#48")
                page.wait_for_timeout(150)
                page.click("#studioPickerList .studio-picker-item >> nth=0")
                page.wait_for_timeout(200)
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_studio_audio.png"))

                cancel_audio_box = page.locator("#studioAudioFileBanner button[onclick='cancelStudioAudioMode()']").bounding_box()
                assert cancel_audio_box and (cancel_audio_box["x"] + cancel_audio_box["width"]) <= 361, (
                    f"Audio cancel button overflows 360px viewport: {cancel_audio_box}"
                )

                # Mobile Presets tab (filter pills + compact list + pagination)
                page.click("#bnav-tab-presets")
                page.wait_for_selector("#presetsGridContainer .preset-card", timeout=5000)
                page.wait_for_timeout(150)
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_presets.png"))

                # Mobile History tab (search + filter + mobile card list + pagination + scroll + 1-line notice bar)
                page.click("#bnav-tab-history")
                page.wait_for_selector("#historyPaginationBar")
                page.wait_for_timeout(200)
                notice_txt_box = page.locator(".history-notice-text").bounding_box()
                refresh_btn_box = page.locator(".history-notice-bar button[onclick='loadHistoryLogs()']").bounding_box()
                assert notice_txt_box and refresh_btn_box and abs(notice_txt_box["y"] - refresh_btn_box["y"]) <= 12, (
                    f"History notice bar wrapped: text={notice_txt_box}, btn={refresh_btn_box}"
                )
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_history.png"))
                hist_scroll = page.evaluate("(() => { const ws = document.querySelector('.main-workspace'); ws.scrollTop = 300; return ws.scrollTop; })()")
                assert hist_scroll > 50, f"Mobile history failed to scroll: scrollTop={hist_scroll}"

                # Mobile Studio repeat pattern 4 chips in one line
                page.click("#bnav-tab-studio")
                page.wait_for_timeout(150)
                p1_box = page.locator("#chipPattern-daily").bounding_box()
                p4_box = page.locator("#chipPattern-once").bounding_box()
                assert p1_box and p4_box and abs(p1_box["y"] - p4_box["y"]) <= 4, (
                    f"Repeat pattern chips wrapped on mobile: p1={p1_box}, p4={p4_box}"
                )
                page.locator("#patternChipGroup").scroll_into_view_if_needed()
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_pattern_row.png"))

                # Mobile Holidays tab: verify scroll & no blank gap
                page.click("#bnav-tab-holidays")
                page.wait_for_selector("#screenHolidayListContainer .holiday-item-row")
                page.wait_for_timeout(200)
                hol_hdr_box = page.locator(".holiday-list-card-header").bounding_box()
                assert hol_hdr_box and hol_hdr_box["height"] < 120, (
                    f"Holiday header has blank gap: {hol_hdr_box}"
                )
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_holidays.png"))
                hol_scroll = page.evaluate("(() => { const ws = document.querySelector('.main-workspace'); ws.scrollTop = 300; return ws.scrollTop; })()")
                assert hol_scroll > 50, f"Mobile holidays failed to scroll: scrollTop={hol_scroll}"

                # Mobile Settings tab: switch to System category, verify 1-line header+save button & scroll
                page.click("#bnav-tab-settings")
                page.wait_for_selector("#btnSettingsCatSystem")
                page.click("#btnSettingsCatSystem")
                page.wait_for_selector("#btnSaveSystemSettings")
                page.wait_for_timeout(200)
                st_title_box = page.locator("#settingsSystemConfigCard .card-title").bounding_box()
                st_btn_box = page.locator("#btnSaveSystemSettings").bounding_box()
                assert st_title_box and st_btn_box and abs(st_title_box["y"] - st_btn_box["y"]) <= 18, (
                    f"Settings header wrapped: title={st_title_box}, btn={st_btn_box}"
                )
                set_scroll = page.evaluate("(() => { const ws = document.querySelector('.main-workspace'); ws.scrollTop = 400; return ws.scrollTop; })()")
                assert set_scroll > 50, f"Mobile settings failed to scroll: scrollTop={set_scroll}"
                page.screenshot(path=str(SCREENSHOT_DIR / "hv_mobile_settings.png"))

                mobile_overflow = page.evaluate(
                    "document.documentElement.scrollWidth > window.innerWidth"
                )
                assert not mobile_overflow, "Mobile (360px) horizontal overflow detected!"

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=3)

        assert not console_errors, f"Console errors: {console_errors} | HTTP >=400: {failed_urls}"
        assert not page_errors, f"Page errors: {page_errors}"
        print("E2E HIGH-VOLUME UI/UX PASSED: 0 console errors, 0 overflows, all assertions passed.")


if __name__ == "__main__":
    run_e2e()
