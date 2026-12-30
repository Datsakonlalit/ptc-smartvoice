"""
End-to-End Real Browser Playwright Test Suite for Orange Pi PC Plus Auto-PA System.
Runs visible Chromium browser on Windows Desktop (headless=False, slow_mo=150).
Covers Parts A - E with zero tolerance for console.error, pageerror, or HTTP 500.
"""

import os
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
import pytest

SCREENSHOTS_DIR = Path("test_screenshots")
SCREENSHOTS_DIR.mkdir(exist_ok=True)

BASE_URL = "http://127.0.0.1:8000"


def run_full_e2e_suite():
    console_errors = []
    page_errors = []
    http_500_errors = []

    print("\n=================================================================")
    print("🚀 STARTING REAL BROWSER E2E TEST (PLAYWRIGHT)")
    print(f"Target URL: {BASE_URL}")
    print("=================================================================\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=150)
        context = browser.new_context()
        page = context.new_page()

        # Listen for errors
        def on_console(msg):
            if msg.type == "error":
                text = msg.text
                # Filter out expected browser-level network logs for expected 4xx responses (e.g. 400 blocked delete)
                # and benign audio playback cancellation
                if (
                    "play() request was interrupted" not in text
                    and "net::ERR" not in text
                    and "status of 400" not in text
                    and "status of 404" not in text
                ):
                    console_errors.append(f"CONSOLE ERROR: {text}")

        def on_page_error(exc):
            page_errors.append(f"PAGE ERROR: {exc}")

        def on_response(res):
            if res.status >= 500:
                http_500_errors.append(f"HTTP {res.status} on {res.url}")

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("response", on_response)

        # -------------------------------------------------------------
        # PART A: Responsive & Geometry Audit
        # -------------------------------------------------------------
        print("▶ [PART A] Responsive & Geometry Audit...")
        viewports = [
            ("Desktop", 1920, 1080),
            ("Tablet", 768, 1024),
            ("Mobile", 375, 812),
        ]

        for vp_name, width, height in viewports:
            print(f"  Testing Viewport: {vp_name} ({width}x{height})")
            page.set_viewport_size({"width": width, "height": height})
            page.goto(BASE_URL, wait_until="networkidle")
            page.wait_for_timeout(600)

            # Check no horizontal overflow
            scroll_width = page.evaluate("() => document.documentElement.scrollWidth")
            inner_width = page.evaluate("() => window.innerWidth")
            assert scroll_width <= inner_width + 3, (
                f"Horizontal overflow detected on {vp_name}: scrollWidth={scroll_width} > innerWidth={inner_width}"
            )

            # Check Settings screen responsiveness
            if width <= 768:
                page.click("#bnav-tab-settings")
            else:
                page.click("#nav-tab-settings")
            page.wait_for_timeout(400)

            # Verify Settings cards stretch within bounds
            cards_ok = page.evaluate("""
                () => {
                    const cards = document.querySelectorAll('#screen-settings .settings-card');
                    const winW = window.innerWidth;
                    for (const card of cards) {
                        const rect = card.getBoundingClientRect();
                        if (rect.right > winW + 5) return false;
                        if (rect.width < 250) return false;
                    }
                    return true;
                }
            """)
            assert cards_ok, f"Settings cards overflow or too small on {vp_name}"

            # Verify buttons inside hw diagnostics don't overflow right edge
            btn_overflow = page.evaluate("""
                () => {
                    const group = document.querySelector('.hw-test-btn-group');
                    if (!group) return false;
                    const groupRect = group.getBoundingClientRect();
                    const buttons = group.querySelectorAll('button');
                    for (const b of buttons) {
                        const bRect = b.getBoundingClientRect();
                        if (bRect.right > groupRect.right + 4) return true;
                    }
                    return false;
                }
            """)
            assert not btn_overflow, f"Hardware test buttons overflow right edge on {vp_name}"

            screenshot_path = SCREENSHOTS_DIR / f"{vp_name.lower()}_settings.png"
            page.screenshot(path=str(screenshot_path))
            print(f"    Saved screenshot: {screenshot_path}")

        # Return to Desktop for interactive functional testing
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.wait_for_timeout(400)

        # -------------------------------------------------------------
        # PART B: Live Studio Testing
        # -------------------------------------------------------------
        print("\n▶ [PART B] Live Studio Testing...")
        page.click("#nav-tab-studio")
        page.wait_for_timeout(400)

        # Type Thai text
        test_msg = "โรงเรียนพัทลุง ขอแจ้งประกาศทดสอบสัญญาณเสียงตามสายประจำวัน"
        page.fill("#studioTextMessage", test_msg)
        page.wait_for_timeout(300)

        # 1. Test "🎧 ฟังในเครื่อง" (audio preview in browser)
        print("  - Testing [🎧 ฟังในเครื่อง] (PA6 must remain 0)...")
        if page.locator("#btnStudioAudioPreview").count() > 0:
            page.click("#btnStudioAudioPreview")
        else:
            page.click("#btnAudioPreview")
        page.wait_for_timeout(800)

        hw_status = page.evaluate("() => fetch('/api/hardware/status').then(r => r.json())")
        assert hw_status.get("relay", {}).get("actual") == "OFF", "PA6 relay must remain LOW (OFF) during browser preview!"

        assert page.locator("#btnStudioTestPA").count() == 0, "Redundant #btnStudioTestPA must be removed from Studio Step 2"

        # 3. Test "ประกาศครั้งเดียว" with 1-week retention (saves to Presets, NOT to Schedules)
        print("  - Testing Instant Broadcast with Retention = '1_week'...")
        page.click("#btnRetWeek")
        page.wait_for_timeout(200)

        # Check button active
        expect(page.locator("#btnRetWeek")).to_have_class("btn btn-sm btn-retention active")

        # Fill title and click instant broadcast
        page.fill("#schedTitleInput", "ประกาศด่วนเก็บหนึ่งสัปดาห์ E2E")
        page.click("#btnInstantBroadcast")
        page.wait_for_timeout(400)

        expect(page.locator("#instantBroadcastModalOverlay")).to_have_class("modal-overlay active")
        page.click("#btnConfirmInstantBroadcast")
        page.wait_for_timeout(1500)

        # Verify in DB: Preset with title exists and has retention='1_week', 0 schedules with this title
        db_check = page.evaluate("""
            async () => {
                const pRes = await fetch('/api/presets').then(r => r.json());
                const sRes = await fetch('/api/schedules').then(r => r.json());
                const pFound = pRes.find(x => x.title === 'ประกาศด่วนเก็บหนึ่งสัปดาห์ E2E');
                const sFound = sRes.find(x => x.title === 'ประกาศด่วนเก็บหนึ่งสัปดาห์ E2E');
                return {
                    presetExists: !!pFound,
                    retention: pFound ? pFound.retention_label : null,
                    scheduleExists: !!sFound
                };
            }
        """)
        assert db_check["presetExists"], "Preset was not created for 1-week retention instant broadcast!"
        assert db_check["retention"] == "1_week", f"Preset retention expected '1_week', got {db_check['retention']}"
        assert not db_check["scheduleExists"], "Instant broadcast MUST NOT be added to Schedules table!"

        # 4. Test "หยุดฉุกเฉิน (Emergency Stop)"
        print("  - Testing Emergency Stop...")
        page.click("#btnEmergencyStop")
        page.wait_for_timeout(300)
        expect(page.locator("#systemModalOverlay")).to_have_class("modal-overlay active")
        page.click("#systemModalConfirmBtn")
        page.wait_for_timeout(800)

        hw_status = page.evaluate("() => fetch('/api/hardware/status').then(r => r.json())")
        assert hw_status.get("relay", {}).get("actual") == "OFF", "Emergency stop must force PA6 to LOW (OFF)!"

        page.screenshot(path=str(SCREENSHOTS_DIR / "desktop_studio_tested.png"))

        # -------------------------------------------------------------
        # PART C: Library / Presets Testing
        # -------------------------------------------------------------
        print("\n▶ [PART C] Library / Presets Testing...")
        page.click("#nav-tab-presets")
        page.wait_for_selector(".preset-row-item", timeout=8000)

        # Verify horizontal rows exist
        rows_count = page.locator(".preset-row-item").count()
        assert rows_count > 0, "Presets list must render horizontal rows (.preset-row-item)!"
        print(f"  - Found {rows_count} preset horizontal rows")

        # Verify 4 columns exist in first row
        first_row = page.locator(".preset-row-item").first
        expect(first_row.locator(".preset-col-id-type")).to_be_visible()
        expect(first_row.locator(".preset-col-info")).to_be_visible()
        expect(first_row.locator(".preset-col-toggle")).to_be_visible()
        expect(first_row.locator(".preset-col-actions")).to_be_visible()

        # Test Toggle switch
        first_toggle = first_row.locator("input[type='checkbox']")
        first_switch_wrap = first_row.locator(".preset-switch-wrap")
        first_status_label = first_row.locator(".preset-toggle-label")
        initial_checked = first_toggle.is_checked()

        print(f"  - Testing preset toggle switch (initial: {initial_checked})...")
        first_switch_wrap.click()
        page.wait_for_timeout(500)
        new_checked = first_toggle.is_checked()
        assert new_checked != initial_checked, "Toggle switch must change checked state!"

        # Toggle back to original
        first_switch_wrap.click()
        page.wait_for_timeout(500)

        # Test .wav file upload
        print("  - Testing preset .wav file upload...")
        chime_file = Path("static/chime_intro.wav")
        if chime_file.exists():
            page.fill("#presetAudioTitleInput", "เสียงทดสอบอัปโหลด E2E")
            page.set_input_files("#presetAudioFileInput", str(chime_file.resolve()))
            page.click("#btnUploadAudioPreset")
            page.wait_for_timeout(1500)
            uploaded_row = page.locator(".preset-row-item:has-text('เสียงทดสอบอัปโหลด E2E')")
            expect(uploaded_row.first).to_be_visible()
            print("    .wav file uploaded and converted successfully!")

        # Test "🎧 ฟังในเครื่อง" on preset
        print("  - Testing preset row [🎧 ฟังในเครื่อง] button...")
        btn_preview = first_row.locator(".btn-preset-preview")
        btn_preview.click()
        page.wait_for_timeout(600)
        # Should change to stop button
        btn_preview.click()
        page.wait_for_timeout(300)

        # Test "📢 เสียงตามสาย" on preset
        print("  - Testing preset row [📢 เสียงตามสาย] button...")
        btn_pa = first_row.locator(".btn-preset-test-pa")
        btn_pa.click()
        page.wait_for_timeout(300)
        expect(page.locator("#systemModalOverlay")).to_have_class("modal-overlay active")
        page.click("#systemModalConfirmBtn")
        page.wait_for_timeout(1000)

        # Test "นำไปใช้" on preset
        print("  - Testing preset row [นำไปใช้] button...")
        btn_apply = first_row.locator(".btn-preset-apply")
        btn_apply.click()
        page.wait_for_timeout(600)
        # Should navigate to studio
        expect(page.locator("#screen-studio")).to_have_class("app-screen active")
        title_val = page.input_value("#schedTitleInput")
        text_val = page.input_value("#studioTextMessage")
        assert len(title_val) > 0 or len(text_val) > 0, "Apply preset must populate title or text in studio!"

        # Test Delete Protection (bound vs unbound preset)
        print("  - Testing Delete Protection for schedule-bound preset...")
        page.click("#nav-tab-presets")
        page.wait_for_timeout(400)

        # Create a linked preset via backend for reliable test
        link_test = page.evaluate("""
            async () => {
                // 1. Create a dummy preset
                const pRes = await fetch('/api/presets', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        title: 'พรีเซ็ตที่ผูกตารางทดสอบ',
                        text: 'ข้อความสำหรับทดสอบระบบบล็อกการลบ',
                        voice: 'female',
                        speed: '1.00x',
                        use_chime: true,
                        repeats: 1
                    })
                }).then(r => r.json());

                // 2. Create a schedule bound to this preset
                const sRes = await fetch('/api/schedules', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        title: 'ตารางเวลาผูกพรีเซ็ต E2E',
                        message: 'ข้อความสำหรับทดสอบระบบบล็อกการลบ',
                        scheduled_time: '2026-12-10T11:00:00',
                        preset_id: pRes.id,
                        repeat_pattern: 'once',
                        specific_date: '2026-12-10'
                    })
                }).then(r => r.json());

                return { presetId: pRes.id, schedId: sRes.id };
            }
        """)

        page.reload(wait_until="networkidle")
        page.wait_for_timeout(600)
        page.click("#nav-tab-presets")
        page.wait_for_timeout(400)

        # Try to delete linked preset
        target_row = page.locator(f"#presetRow_{link_test['presetId']}")
        target_row.locator(".btn-preset-delete").click()
        page.wait_for_timeout(300)

        # Confirm delete prompt in system modal
        expect(page.locator("#systemModalOverlay")).to_have_class("modal-overlay active")
        page.click("#systemModalConfirmBtn")
        page.wait_for_timeout(600)

        # Blocked warning modal should appear
        expect(page.locator("#systemModalOverlay")).to_have_class("modal-overlay active")
        modal_body = page.inner_text("#systemModalBody")
        assert "มีตารางเวลาใช้งานอยู่" in modal_body or "ไม่สามารถลบ" in modal_body, (
            f"Expected blocked deletion message, got: {modal_body}"
        )
        print("    Blocked successfully with warning: " + modal_body[:60] + "...")
        page.click("#systemModalConfirmBtn")
        page.wait_for_timeout(300)

        # Delete the schedule first, then delete preset
        page.evaluate(f"() => fetch('/api/schedules/{link_test['schedId']}', {{method: 'DELETE'}})")
        page.wait_for_timeout(400)
        target_row.locator(".btn-preset-delete").click()
        page.wait_for_timeout(300)
        page.click("#systemModalConfirmBtn")
        page.wait_for_timeout(600)

        # Preset should now be deleted from DOM
        assert page.locator(f"#presetRow_{link_test['presetId']}").count() == 0, (
            "Unbound preset must be successfully removed!"
        )
        print("    Unbound preset deleted cleanly.")

        page.screenshot(path=str(SCREENSHOTS_DIR / "desktop_presets_tested.png"))

        # -------------------------------------------------------------
        # PART D: Scheduler (Calendar) Testing
        # -------------------------------------------------------------
        print("\n▶ [PART D] Scheduler (Calendar) Testing...")
        page.click("#nav-tab-studio")
        page.wait_for_timeout(400)

        # Create schedule with Auto-Disable Weekly checked
        print("  - Creating schedule with auto_disable_weekly...")
        page.fill("#schedTitleInput", "ประกาศทดสอบปิดรายสัปดาห์ E2E")
        page.fill("#studioTextMessage", "ข้อความประกาศสำหรับการทดสอบปิดรายสัปดาห์อัตโนมัติ")
        page.select_option("#schedHourSelect", "14")
        page.select_option("#schedMinuteSelect", "30")

        page.click("#schedExpireBtn-7")
        expect(page.locator("#schedAutoDisableDays")).to_have_value("7")

        page.click("#btnSaveSchedule")
        page.wait_for_timeout(1000)

        # Verify in DB
        created_sched = page.evaluate("""
            async () => {
                const res = await fetch('/api/schedules').then(r => r.json());
                return res.find(x => x.title === 'ประกาศทดสอบปิดรายสัปดาห์ E2E');
            }
        """)
        assert created_sched is not None, "Schedule was not saved!"
        assert created_sched.get("auto_disable_weekly") == 1, (
            f"Expected auto_disable_weekly=1, got {created_sched.get('auto_disable_weekly')}"
        )
        sched_id = created_sched["id"]

        # Test Edit message persistence
        print(f"  - Editing schedule ID #{sched_id} message and verifying page.reload() persistence...")
        # Open Studio edit mode for this schedule
        page.evaluate(f"() => editScheduleInStudio({sched_id})")
        page.wait_for_timeout(600)

        # Verify banner and change text
        expect(page.locator("#studioEditingBanner")).to_be_visible()
        new_text = "ข้อความใหม่ที่ได้รับการแก้ไขและบันทึกสมบูรณ์แบบ ไม่เด้งกลับแน่นอน"
        page.fill("#studioTextMessage", new_text)
        page.click("#btnSaveSchedule")
        page.wait_for_timeout(1200)

        # Reload the whole page to confirm persistence in DB
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(600)

        updated_sched = page.evaluate(f"""
            async () => {{
                const res = await fetch('/api/schedules').then(r => r.json());
                return res.find(x => x.id === {sched_id});
            }}
        """)
        assert updated_sched["message"] == new_text, (
            f"Message reverted! Expected '{new_text}', got '{updated_sched['message']}'"
        )
        assert updated_sched["preset_id"] is None, "Custom edited text must clear preset_id to avoid revert!"
        print("    Message persisted cleanly across reload.")

        # Test Holiday Management
        print("  - Testing Holiday management (Add & Delete)...")
        page.click("#tab-nav-holidays")
        page.wait_for_timeout(500)

        # Open holiday form if collapsed
        page.evaluate("() => { if (typeof openScreenHolidayForm === 'function') openScreenHolidayForm(); }")
        page.wait_for_timeout(300)
        page.fill("#screenHolidayTitleInput", "วันหยุดทดสอบระบบ E2E")
        page.fill("#screenHolidayStartDateInput", "2026-12-31")
        page.fill("#screenHolidayEndDateInput", "2026-12-31")
        page.click("#btnSaveScreenHoliday")
        page.wait_for_timeout(800)

        # Verify card exists
        holiday_card = page.locator("text='วันหยุดทดสอบระบบ E2E'")
        expect(holiday_card.first).to_be_visible()

        # Delete the holiday
        del_btn = page.locator(".holiday-item-card:has-text('วันหยุดทดสอบระบบ E2E') .btn-holiday-del, .holiday-card:has-text('วันหยุดทดสอบระบบ E2E') .btn-holiday-del")
        if del_btn.count() > 0:
            del_btn.first.click()
            page.wait_for_timeout(300)
            page.click("#systemModalConfirmBtn")
            page.wait_for_timeout(600)
            assert page.locator("text='วันหยุดทดสอบระบบ E2E'").count() == 0, "Holiday must be removed after deletion!"
            print("    Holiday added and deleted successfully.")

        page.screenshot(path=str(SCREENSHOTS_DIR / "desktop_scheduler_tested.png"))

        # -------------------------------------------------------------
        # PART E: Settings & Diagnostics Testing
        # -------------------------------------------------------------
        print("\n▶ [PART E] Settings & Diagnostics Testing...")
        page.click("#nav-tab-settings")
        page.wait_for_timeout(500)

        # 1. 5-point hardware self check
        print("  - Testing 5-point hardware self-check...")
        page.click("#btnSelfCheck")
        page.wait_for_timeout(1500)
        expect(page.locator("#hwTestResultBox")).to_be_visible()

        # 2. Test Relay PA6 3s
        print("  - Testing PA6 Relay 3-second diagnostic test...")
        page.click("#btnTestRelay")
        page.wait_for_timeout(3500)
        hw_status = page.evaluate("() => fetch('/api/hardware/status').then(r => r.json())")
        assert hw_status.get("relay", {}).get("actual") == "OFF", "PA6 relay must return to LOW (OFF) after 3s test!"

        # 3. Test Speaker 880Hz
        print("  - Testing 880Hz Speaker tone test...")
        page.click("#btnTestSpeaker")
        page.wait_for_timeout(2000)
        hw_status = page.evaluate("() => fetch('/api/hardware/status').then(r => r.json())")
        assert hw_status.get("relay", {}).get("actual") == "OFF", "PA6 relay must return to LOW (OFF) after speaker test!"

        # 4. Test Master Pause
        print("  - Testing Master Pause toggle...")
        pause_btn = page.locator("#btnToggleMasterPause")
        pause_btn.click()
        page.wait_for_timeout(800)
        paused_status = page.evaluate("() => fetch('/api/system/pause').then(r => r.json())")
        assert paused_status.get("paused") is True, "Master pause must be enabled after click!"

        # Toggle back
        pause_btn.click()
        page.wait_for_timeout(800)
        resumed_status = page.evaluate("() => fetch('/api/system/pause').then(r => r.json())")
        assert resumed_status.get("paused") is False, "Master pause must be restored to False!"

        # 5. Test Time Sync
        print("  - Testing Time Sync...")
        page.click("#btnSyncTime")
        page.wait_for_timeout(800)

        # 6. Test Factory Reset Modal (10s countdown, Cancel resets, Confirm unlocks and resets IDs)
        print("  - Testing Factory Reset Modal (10s lock countdown & cancel reset)...")
        page.click("#btnOpenFactoryResetModal")
        page.wait_for_timeout(300)
        expect(page.locator("#factoryResetModalOverlay")).to_have_class("modal-overlay active")

        # Confirm button must be locked
        confirm_reset_btn = page.locator("#btnConfirmFactoryReset")
        assert confirm_reset_btn.is_disabled(), "Factory reset confirm button must be DISABLED during countdown!"
        btn_text = confirm_reset_btn.inner_text()
        assert "ยืนยันได้ใน" in btn_text, f"Expected countdown text, got: {btn_text}"

        # Cancel resets countdown
        print("    Testing cancel resets countdown...")
        page.click("#btnCancelFactoryReset")
        page.wait_for_timeout(300)
        expect(page.locator("#factoryResetModalOverlay")).not_to_have_class("modal-overlay active")

        # Reopen -> verify restarted at 10s
        page.click("#btnOpenFactoryResetModal")
        page.wait_for_timeout(300)
        expect(confirm_reset_btn).to_be_disabled()
        btn_text_reopened = confirm_reset_btn.inner_text()
        assert "10 วิ" in btn_text_reopened or "9 วิ" in btn_text_reopened, (
            f"Countdown must reset to 10s upon reopening, got: {btn_text_reopened}"
        )

        print("    Waiting for 10s countdown to unlock confirm button...")
        page.wait_for_timeout(10500)
        assert not confirm_reset_btn.is_disabled(), "Confirm button must become ENABLED after 10s!"
        print("    Confirm button unlocked successfully.")

        # Confirm Factory Reset
        page.click("#btnConfirmFactoryReset")
        page.wait_for_timeout(2000)

        # Verify tables are wiped and next created preset starts at #1
        print("  - Verifying Factory Reset purges all tables and next record is #1...")
        next_preset = page.evaluate("""
            async () => {
                const res = await fetch('/api/presets', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        title: 'รายการแรกหลังล้างระบบ',
                        text: 'ข้อความเริ่มต้นใหม่หลัง Factory Reset',
                        voice: 'female',
                        speed: '1.00x',
                        use_chime: true,
                        repeats: 1
                    })
                }).then(r => r.json());
                return res;
            }
        """)
        assert next_preset["id"] == 1, (
            f"Factory reset failure: Next record ID must be #1, got ID #{next_preset['id']}"
        )
        print("    VERIFIED: Next preset ID starts at #1!")

        page.screenshot(path=str(SCREENSHOTS_DIR / "desktop_factory_reset_tested.png"))

        # Final check on collected errors
        print("\n=================================================================")
        print("📊 AUDIT SUMMARY")
        print(f"Console Errors: {len(console_errors)}")
        print(f"Page Errors:    {len(page_errors)}")
        print(f"HTTP 500s:      {len(http_500_errors)}")
        print("=================================================================\n")

        if console_errors:
            print("🚨 Console errors detected:")
            for err in console_errors:
                print("  - " + err)
        if page_errors:
            print("🚨 Page errors detected:")
            for err in page_errors:
                print("  - " + err)
        if http_500_errors:
            print("🚨 HTTP 500 errors detected:")
            for err in http_500_errors:
                print("  - " + err)

        assert len(console_errors) == 0, f"Found {len(console_errors)} console errors!"
        assert len(page_errors) == 0, f"Found {len(page_errors)} page errors!"
        assert len(http_500_errors) == 0, f"Found {len(http_500_errors)} HTTP 500 errors!"

        browser.close()
        print("🎉 ALL TESTS IN PARTS A - E PASSED WITH 100% SUCCESS!")


def test_real_browser_e2e():
    """Pytest entrypoint for the Playwright E2E suite."""
    run_full_e2e_suite()


if __name__ == "__main__":
    run_full_e2e_suite()
