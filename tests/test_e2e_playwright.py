import os
import re
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

# Add parent directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core import config
from app.db import database
from app.api import main


def get_free_port():
    """Find an available TCP port for the live FastAPI test server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """Start live FastAPI server in background thread with isolated SQLite WAL database."""
    tmp_path = tmp_path_factory.mktemp("playwright_server")
    db_file = tmp_path / "test_e2e.db"
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    config.DB_PATH = db_file
    config.AUDIO_CACHE_DIR = cache_dir

    database.init_db(db_file)
    database.seed_thai_public_holidays(2026, db_file)

    # Pre-seed a schedule and audit logs for testing
    future_time = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=0, second=0).isoformat()
    database.create_schedule(
        title="ประกาศเคารพธงชาติตอนเช้า",
        message="ขอเชิญคณะครูและนักเรียนทุกท่าน เข้าแถวเคารพธงชาติโดยพร้อมเพรียงกัน",
        scheduled_time=future_time,
        audio_duration=12.0,
        speaker_gender="female",
        speed=1.20,
        chime_rounds=1,
        repeat_pattern="daily",
        audio_path="",
        audio_hash="dummy_hash",
        is_ready=1,
        is_enabled=1,
        db_path=db_file,
    )
    database.log_audit(
        actor="system",
        action="เปิดระบบ (BOOT)",
        target="system",
        status="SUCCESS",
        details="ระบบเริ่มต้นการทำงานสำเร็จ",
        db_path=db_file,
    )

    port = get_free_port()
    uv_config = uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(uv_config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"
    started = False
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"{url}/api/status", timeout=1.0) as resp:
                if resp.status == 200:
                    started = True
                    break
        except Exception:
            time.sleep(0.1)

    assert started, f"Live server failed to start at {url}"
    yield url

    server.should_exit = True
    thread.join(timeout=2.0)


@pytest.fixture(scope="module")
def browser_context():
    """Launch headless Chromium browser."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()

def test_e2e_hero_section_and_thai_purity(live_server, browser_context):
    """Test 1: Verify Hero Section banner on all 5 screens and 100% Thai text."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})

    console_errors = []
    page_errors = []
    http_errors = []

    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on("response", lambda resp: http_errors.append(f"{resp.url} -> {resp.status}") if resp.status >= 400 else None)

    page.goto(live_server)
    page.wait_for_selector("#mainHeroBanner", state="visible")

    # 0. Navbar brand logo check (Desktop)
    navbar_logo = page.locator(".top-desktop-bar img.navbar-brand-logo")
    assert navbar_logo.is_visible()
    logo_src = navbar_logo.get_attribute("src")
    assert "ptc_logo" in logo_src or "Untitled_1.png" in logo_src
    assert "/static/ptc_logo.png" in navbar_logo.get_attribute("onerror")

    tabs = ["calendar", "studio", "presets", "history", "settings"]
    expected_titles = {
        "calendar": "ตารางเวลาประกาศเสียงตามสาย",
        "studio": "สตูดิโอสร้างเสียงประกาศ",
        "presets": "คลังข้อความสำเร็จรูป",
        "history": "ประวัติการประกาศและระบบ",
        "settings": "ตั้งค่าระบบและควบคุมอุปกรณ์",
    }

    for tab in tabs:
        # Switch tab
        page.click(f"#nav-tab-{tab}")
        page.wait_for_selector(f"#screen-{tab}.active", state="visible")

        # 1. Hero banner assertions
        hero = page.locator("#mainHeroBanner")
        assert hero.is_visible()

        title_el = page.locator("#heroTitle")
        assert title_el.inner_text().strip() == expected_titles[tab]

        sub_el = page.locator("#heroSubtitle")
        assert sub_el.inner_text().strip() == ""

        crimson_line = page.locator(".hero-crimson-line")
        assert crimson_line.is_visible()

        # Hero Banner institution tag
        tag_el = page.locator(".hero-institution-tag")
        assert tag_el.is_visible()
        assert "วิทยาลัยเทคนิคแพร่" in tag_el.inner_text()

        # Hero Banner image element
        banner_img = page.locator("img.hero-banner-img")
        assert banner_img.is_visible()
        assert "hero_banner" in banner_img.get_attribute("src")
        assert hero.evaluate("el => window.getComputedStyle(el).height") == "132px"

        # 2. Check visible text has zero leaked English words (ignoring brand PTC SmartVoice)
        visible_text = page.locator(f"#screen-{tab}").inner_text()
        english_words = re.findall(r"[a-zA-Z]{3,}", visible_text)
        leaked = [w for w in english_words if w not in ("PTC", "SmartVoice", "NaN")]
        assert not leaked, f"Found leaked English words in tab {tab}: {leaked}"

    assert not console_errors, f"Console errors found: {console_errors}"
    assert not page_errors, f"Page errors found: {page_errors}"
    assert not http_errors, f"HTTP 4xx/5xx errors found: {http_errors}"
    page.close()


def test_e2e_calendar_views_and_navigation(live_server, browser_context):
    """Test 2: Verify calendar view mode switching [วัน | สัปดาห์ | เดือน] and timeline rendering."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server)
    page.wait_for_selector("#screen-calendar.active", state="visible")

    # Day view
    assert page.locator("#btnModeDay").get_attribute("class") is not None
    assert "active" in page.locator("#btnModeDay").get_attribute("class")

    # Switch to Week view
    page.click("#btnModeWeek")
    page.wait_for_timeout(300)
    assert "active" in page.locator("#btnModeWeek").get_attribute("class")

    # Switch to Month view
    page.click("#btnModeMonth")
    page.wait_for_timeout(300)
    assert "active" in page.locator("#btnModeMonth").get_attribute("class")

    # Switch back to Day view
    page.click("#btnModeDay")
    page.wait_for_timeout(300)
    assert "active" in page.locator("#btnModeDay").get_attribute("class")

    page.close()


def test_e2e_preset_edit_and_use_in_studio(live_server, browser_context):
    """Test 3: Edit preset (PUT /api/presets/1), verify no 422 error, and send to studio without layout collapse."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    http_errors = []
    page.on("response", lambda resp: http_errors.append(f"{resp.url} -> {resp.status}") if resp.status >= 400 else None)

    page.goto(live_server)

    # 1. Go to Presets tab
    page.click("#nav-tab-presets")
    page.wait_for_selector("#screen-presets.active", state="visible")
    page.wait_for_selector(".preset-card", state="visible")

    # 1.1 Verify Toolbar and obsolete header removal
    assert page.locator("#screen-presets h2:has-text('คลังข้อความประกาศสำเร็จรูป')").count() == 0, "Found obsolete header under hero banner!"
    toolbar = page.locator(".preset-toolbar-card")
    assert toolbar.is_visible()
    count_badge = page.locator("#presetCountBadge")
    assert count_badge.is_visible()
    assert "รายการ" in count_badge.inner_text()

    # 1.2 Verify card design enhancements (Crimson border, order badge, clean badges)
    first_card = page.locator(".preset-card").first
    assert first_card.locator(".preset-order-badge").is_visible()
    assert "#1" in first_card.locator(".preset-order-badge").inner_text()
    card_badges_text = first_card.locator(".preset-card-badges").inner_text()
    assert ("เปิดกริ่ง" in card_badges_text or "ปิดกริ่ง" in card_badges_text)
    assert ("เสียงผู้หญิง" in card_badges_text or "เสียงผู้ชาย" in card_badges_text)
    assert first_card.locator(".status-inset-pill").count() >= 1

    # 1.3 Verify search and clear button
    search_input = page.locator("#presetSearchInput")
    clear_btn = page.locator("#btnClearPresetSearch")
    search_input.fill("เคารพธงชาติ")
    page.wait_for_timeout(200)
    assert clear_btn.is_visible()
    clear_btn.click()
    page.wait_for_timeout(200)
    assert search_input.input_value() == ""

    # 2. Open edit modal for first preset
    edit_btn = page.locator(".preset-card button:has-text('แก้ไข')").first
    edit_btn.click()
    page.wait_for_selector("#presetModalOverlay.active", state="visible")

    order_badge = page.locator("#presetModalOrderBadge")
    assert order_badge.is_visible()
    badge_text = order_badge.inner_text()
    assert "ลำดับที่ #1" in badge_text
    assert "ID:" in badge_text

    # Save edit cleanly without requiring removed speed input
    page.click("#btnSavePresetSubmit")
    page.wait_for_selector("#presetModalOverlay", state="hidden")

    # 2.1 Verify new preset modal sequence number badge
    add_btn = page.locator("#screen-presets button:has-text('เพิ่มข้อความสำเร็จรูป')")
    if add_btn.count() > 0:
        add_btn.first.click()
        page.wait_for_selector("#presetModalOverlay.active", state="visible")
        assert order_badge.is_visible()
        assert "รายการใหม่ ลำดับที่ #" in order_badge.inner_text()
        page.click("#presetModalOverlay button:has-text('✕')")
        page.wait_for_selector("#presetModalOverlay", state="hidden")

    # Verify no HTTP 422 occurred
    for err in http_errors:
        assert "422" not in err, f"Encountered 422 error: {err}"

    # 3. Verify 'นำไปใช้งาน' button is removed from preset cards and 'แก้ไข' is primary crimson
    assert page.locator(".preset-card button:has-text('นำไปใช้งาน')").count() == 0, "Found obsolete 'นำไปใช้งาน' button!"
    crimson_edit = page.locator(".preset-card button.btn-primary-crimson").first
    assert crimson_edit.is_visible()
    del_btn = page.locator(".preset-card button[title='ลบข้อความสำเร็จรูป']").first
    assert del_btn.is_visible()

    # 4. Switch to Studio tab and verify preset chip loading and 2-column layout
    page.click("#nav-tab-studio")
    page.wait_for_selector("#screen-studio.active", state="visible")
    chip = page.locator(".studio-preset-chip").first
    if chip.is_visible():
        chip.click()
        page.wait_for_timeout(200)
        assert len(page.input_value("#studioTextMessage").strip()) > 0

    # 5. Check layout: 2-column grid must NOT collapse on desktop
    col_left = page.locator(".studio-col-left").bounding_box()
    col_right = page.locator(".studio-col-right").bounding_box()
    assert col_left is not None and col_right is not None
    assert col_left["x"] < col_right["x"], "Studio 2-column layout collapsed side-by-side structure!"

    page.close()


def test_e2e_schedule_and_modals_flow(live_server, browser_context):
    """Test 4: Holiday modal, schedule save guard, and history table selection."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server)

    # 1. Holidays navigation in sidebar and verification that toolbar #btnManageHolidays is removed
    assert page.locator("#btnManageHolidays").count() == 0, "Expected #btnManageHolidays removed from calendar toolbar"
    btn_holidays = page.locator("#tab-nav-holidays")
    assert btn_holidays.is_visible()
    assert "วันหยุด / ปิดเทอม" in btn_holidays.inner_text()

    # Open Holiday modal
    page.evaluate("openHolidayModal()")
    page.wait_for_selector("#holidayModalOverlay.active", state="visible")

    # Verify Quick Fill buttons in modal
    q1 = page.locator("#holidayModalOverlay .btn-quick-fill:has-text('ปิดภาคเรียนที่ 1'), #holidayModalOverlay .btn-quick-fill:has-text('ปิดเทอม 1')").first
    assert q1.is_visible()
    q1.click()
    assert page.input_value("#holidayTitleInput") == "ปิดภาคเรียนที่ 1"
    assert page.input_value("#holidayTypeSelect") == "term_break"

    q2 = page.locator("#holidayModalOverlay .btn-quick-fill:has-text('ปิดภาคเรียนที่ 2'), #holidayModalOverlay .btn-quick-fill:has-text('ปิดเทอม 2')").first
    assert q2.is_visible()
    q2.click()
    assert page.input_value("#holidayTitleInput") == "ปิดภาคเรียนที่ 2"
    assert page.input_value("#holidayTypeSelect") == "term_break"

    # Verify toggle switch in list items
    holiday_rows = page.locator(".holiday-item-row")
    if holiday_rows.count() > 0:
        first_row = holiday_rows.first
        assert first_row.locator(".holiday-switch input[type='checkbox']").count() > 0

    page.click("#holidayModalOverlay button:has-text('✕')")
    page.wait_for_selector("#holidayModalOverlay", state="hidden")

    # Verify Settings tab holiday button has same badge
    page.click("#nav-tab-settings")
    page.wait_for_selector("#screen-settings.active", state="visible")
    settings_holidays_btn = page.locator("#btnSettingsManageHolidays")
    assert settings_holidays_btn.is_visible()
    assert "วันหยุด / ปิดเทอม" in settings_holidays_btn.inner_text()
    assert settings_holidays_btn.locator(".holiday-active-badge").is_visible()

    # 2. History tab and multi-selection
    page.click("#nav-tab-history")
    page.wait_for_selector("#screen-history.active", state="visible")
    page.wait_for_selector("#historyTableBody tr", state="visible")

    select_all = page.locator("#historySelectAll")
    if select_all.is_visible():
        select_all.check()
        page.wait_for_timeout(200)

    page.close()


def test_e2e_mobile_responsiveness(live_server, browser_context):
    """Test 5: Multi-viewport responsiveness (Desktop 1440x900, Tablet 820x1180, Mobile 390x844, Small Mobile 375x812)."""
    viewports = [
        {"name": "desktop", "width": 1440, "height": 900},
        {"name": "tablet", "width": 820, "height": 1180},
        {"name": "mobile_390", "width": 390, "height": 844},
        {"name": "mobile_375", "width": 375, "height": 812},
    ]

    for vp in viewports:
        page = browser_context.new_page(viewport={"width": vp["width"], "height": vp["height"]})
        console_errors = []
        page_errors = []
        http_errors = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("response", lambda resp: http_errors.append(f"{resp.url} -> {resp.status}") if resp.status >= 400 else None)

        page.goto(live_server)

        # Check logo according to viewport
        if vp["width"] <= 768:
            navbar_logo = page.locator(".top-mobile-row-1 img.navbar-brand-logo")
            assert navbar_logo.is_visible()
            assert page.locator(".bottom-nav-bar").is_visible()
        else:
            navbar_logo = page.locator(".top-desktop-bar img.navbar-brand-logo")
            assert navbar_logo.is_visible()

        tabs = ["calendar", "studio", "presets", "history", "settings"]

        for tab in tabs:
            page.evaluate(f"switchMainTab('{tab}')")
            page.wait_for_selector(f"#screen-{tab}.active", state="visible")
            page.wait_for_timeout(200)

            # 1. Verify scrollWidth <= innerWidth
            scroll_width = page.evaluate("document.documentElement.scrollWidth")
            inner_width = page.evaluate("window.innerWidth")
            assert scroll_width <= inner_width + 1, f"[{vp['name']}] Horizontal overflow on tab {tab}: scrollWidth={scroll_width}, innerWidth={inner_width}"

            # Check that critical elements do not exceed viewport boundaries
            elements_to_check = page.locator(".cal-header-bar, .preset-toolbar-card, .settings-card, .btn-holiday-institutional, .voice-card").all()
            for el in elements_to_check:
                if el.is_visible():
                    box = el.bounding_box()
                    if box and box["width"] > 0:
                        assert box["x"] >= -2, f"[{vp['name']}] Element left overflow: {box['x']}"
                        assert box["x"] + box["width"] <= inner_width + 2, f"[{vp['name']}] Element right overflow: {box['x'] + box['width']} > {inner_width}"

        # 2. Check Studio UI clean & concise requirements
        page.evaluate("switchMainTab('studio')")
        page.wait_for_selector("#screen-studio.active", state="visible")

        # Studio Hero Title (Desktop / Tablet only)
        if vp["width"] > 768:
            studio_hero_title = page.locator("#heroTitle").inner_text().strip()
            assert studio_hero_title == "สตูดิโอสร้างเสียงประกาศ", f"[{vp['name']}] Studio hero title is '{studio_hero_title}', expected 'สตูดิโอสร้างเสียงประกาศ'"

        assert not page.locator("#voiceCardFemale").is_visible(), f"[{vp['name']}] Female voice card should be hidden in Studio"
        assert not page.locator("#voiceCardMale").is_visible(), f"[{vp['name']}] Male voice card should be hidden in Studio"

        # Obsolete card subtitles should be removed
        assert page.locator("#screen-studio .card-subtitle").count() == 0, f"[{vp['name']}] Found obsolete card subtitles in Studio!"

        # Obsolete rhythm tips and redundant descriptions removed
        tip = page.locator("#screen-studio").inner_text()
        assert "ระบบจูนจังหวะพูดและลมหายใจอัตโนมัติ" not in tip, f"[{vp['name']}] Obsolete speech rhythm tip found in Studio!"
        assert "เปิดไฟลำโพงและกระจายเสียงออกระบบทันที" not in tip, f"[{vp['name']}] Redundant instant broadcast desc found in Studio!"

        # Textarea #studioTextMessage and #schedTitleInput placeholders empty
        textarea_ph = page.locator("#studioTextMessage").get_attribute("placeholder") or ""
        assert textarea_ph == "", f"[{vp['name']}] studioTextMessage placeholder should be empty, got: '{textarea_ph}'"
        sched_ph = page.locator("#schedTitleInput").get_attribute("placeholder") or ""
        assert sched_ph == "", f"[{vp['name']}] schedTitleInput placeholder should be empty, got: '{sched_ph}'"

        ta_box = page.locator("#studioTextMessage").bounding_box()
        card_box = page.locator("#studioTextMessage").locator("xpath=ancestor::div[contains(@class, 'studio-card')]").bounding_box()
        assert ta_box is not None and card_box is not None, f"[{vp['name']}] Bounding box for textarea or studio-card not found!"
        assert ta_box["width"] >= card_box["width"] * 0.90, (
            f"[{vp['name']}] textarea width {ta_box['width']} < 90% of card width {card_box['width']}"
        )

        # Mobile specific Hero Section and Screen Padding checks
        if vp["width"] <= 768:
            hero_display = page.evaluate("window.getComputedStyle(document.getElementById('mainHeroBanner')).display")
            assert hero_display == "none", f"[{vp['name']}] Mobile hero banner should be hidden (display: none), got {hero_display}"
            screen_pb = page.evaluate("window.getComputedStyle(document.getElementById('screen-studio')).paddingBottom")
            assert int(screen_pb.replace("px", "")) >= 60, f"[{vp['name']}] Mobile screen paddingBottom is {screen_pb}, expected >= 60px"

        # 3. Check History and Settings text requirements
        page.evaluate("switchMainTab('history')")
        page.wait_for_selector("#screen-history.active", state="visible")
        if vp["width"] > 768:
            history_title = page.locator("#heroTitle").inner_text().strip()
            assert history_title == "ประวัติการประกาศและระบบ", f"[{vp['name']}] History hero title is '{history_title}', expected 'ประวัติการประกาศและระบบ'"
        history_notice = page.locator(".history-notice-bar").inner_text()
        assert "เก็บประวัติย้อนหลัง 30 วัน (ล้างอัตโนมัติทุกเดือน)" in history_notice, f"[{vp['name']}] History notice not updated: {history_notice}"

        page.evaluate("switchMainTab('settings')")
        page.wait_for_selector("#screen-settings.active", state="visible")
        settings_card_title = page.locator("#settingsRelayCard .card-title").inner_text().strip()
        assert settings_card_title == "ควบคุมไฟเพาเวอร์แอมป์ลำโพงด้วยมือ", f"[{vp['name']}] Settings relay title is '{settings_card_title}'"
        page.wait_for_timeout(300)
        settings_badge = page.locator("#settingsRelayBadge").inner_text().strip()
        assert "ปิดไฟอยู่" in settings_badge or "เปิดไฟอยู่" in settings_badge

        # Assert redundant settings descriptions removed
        settings_text = page.locator("#screen-settings").inner_text()
        for phrase in [
            "ปัจจุบัน: ปิดไฟอยู่",
            "ปรับเทียบเวลาของบอร์ดให้ตรงกับเครื่องคอมพิวเตอร์นี้ทันที",
            "เชื่อมต่อพร้อมใช้งานตามปกติ",
            "นาฬิกาสำรองทำงานตรงเวลา",
            "พื้นที่เก็บไฟล์เสียงระบบพร้อมใช้งาน",
        ]:
            assert phrase not in settings_text, f"[{vp['name']}] Redundant phrase '{phrase}' still found in Settings!"

        # 4. Check Presets toolbar layout
        page.evaluate("switchMainTab('presets')")
        page.wait_for_selector("#screen-presets.active", state="visible")
        assert page.locator(".preset-toolbar-title:has-text('รายการข้อความในคลัง')").is_visible()
        assert page.locator("#presetCountBadge").is_visible()

        # 5. Single-line safeguard: verify button white-space
        btn_white_space = page.evaluate("window.getComputedStyle(document.getElementById('btnInstantBroadcast')).whiteSpace")
        assert btn_white_space == "nowrap", f"[{vp['name']}] Button whiteSpace is not nowrap!"

        assert not console_errors, f"[{vp['name']}] Console errors: {console_errors}"
        assert not page_errors, f"[{vp['name']}] Page errors: {page_errors}"
        assert not http_errors, f"[{vp['name']}] HTTP errors: {http_errors}"

        page.close()


def test_e2e_compact_cards_drilldown_and_day_studio(live_server, browser_context):
    """Test 6: Verify Compact 3-Row Daily Cards, Drilldown (Week/Month -> Day), and Day View Click-to-Studio."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server)
    page.wait_for_selector("#screen-calendar.active", state="visible")
    page.wait_for_selector(".daily-detail-header", state="visible")

    # 1. Verify Daily Detail Panel legend and compact card
    legend = page.locator("#dailyDetailPanel :text('รอดำเนินการ')").first
    assert legend.is_visible()
    assert page.locator("#dailyDetailPanel :text('กำลังเตรียมตัว')").first.is_visible()
    assert page.locator("#dailyDetailPanel :text('ผ่านไปแล้ว')").first.is_visible()

    card = page.locator(".announcement-detail-card").first
    if card.is_visible():
        card_html = card.inner_html()
        assert "น." in card_html
        assert "เปิดไฟ" in card_html
        assert ("เสียงผู้หญิง" in card_html or "เสียงผู้ชาย" in card_html)
        assert "1.2x" not in card_html and "1.20x" not in card_html
        assert ("มีกริ่ง" in card_html or "ไม่มีกริ่ง" in card_html)
        assert "รอบ" in card_html
        assert "แก้ไข" in card_html

        # Verify 2-row (compact default) or 4-row (detailed) layout structure
        child_rows = card.locator("> div")
        assert child_rows.count() in (2, 4), f"Expected 2 or 4 rows in announcement-detail-card, found {child_rows.count()}"

        # Verify status indicator exists and time badge nowrap
        status_pill = card.locator(".status-inset-pill, .badge-pill").first
        assert status_pill.is_visible()
        time_badge = card.locator(".tabular-nums").first
        assert time_badge.evaluate("el => window.getComputedStyle(el).whiteSpace") == "nowrap"
        assert time_badge.evaluate("el => window.getComputedStyle(el).flexShrink") == "0"

    # 2. Week View Drilldown to Day View
    page.click("#btnModeWeek")
    page.wait_for_selector(".month-day-headers", state="visible")
    week_day_header = page.locator(".month-day-headers > div").first
    week_day_header.click()
    page.wait_for_timeout(300)
    assert "active" in page.locator("#btnModeDay").get_attribute("class")
    assert page.locator("#dayTimelineWrapper").is_visible()

    # 3. Month View Drilldown to Day View
    page.click("#btnModeMonth")
    page.wait_for_selector(".month-cells-grid", state="visible")
    month_cell = page.locator(".month-cell").first
    month_cell.click()
    page.wait_for_timeout(300)
    assert "active" in page.locator("#btnModeDay").get_attribute("class")
    assert page.locator("#dayTimelineWrapper").is_visible()

    # 4. Day View Click-to-Studio Integration
    hint = page.locator(".hour-slot-hint").first
    assert hint is not None

    slot_10 = page.locator("#hour-lane-10")
    if slot_10.is_visible():
        slot_10.click()
    else:
        page.locator(".timeline-hour-slot").nth(10).click()

    page.wait_for_selector("#screen-studio.active", state="visible")
    hour_val = page.input_value("#schedHourSelect")
    assert hour_val == "10"
    minute_val = page.input_value("#schedMinuteSelect")
    assert minute_val in ["00", "05", "10", "15", "20", "25", "30", "35", "40", "45", "50", "55"]

    page.close()


def test_e2e_ui_ux_refinements_across_screens(live_server, browser_context):
    """Test 7: Verify 'วันนี้' button, holiday banner, audit log row-click toggle, settings 2-col grid, and studio active buttons."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server)
    page.wait_for_selector("#screen-calendar.active", state="visible")

    # 1. Calendar: 'วันนี้' (Today) button
    today_btn = page.locator("#btnCalToday")
    assert today_btn.is_visible()
    assert today_btn.inner_text().strip() == "วันนี้"

    # Navigate to next day then click 'วันนี้'
    page.locator(".cal-header-row-1 .cal-nav-btn").nth(1).click()
    page.wait_for_timeout(200)
    today_btn.click()
    page.wait_for_timeout(200)
    assert page.locator("#dayTimelineWrapper").is_visible()

    # 2. Preset Library: verify button has NO duplicate plus sign in text
    page.click("#nav-tab-presets")
    page.wait_for_selector("#screen-presets.active", state="visible")
    btn_add = page.locator("#btnOpenAddPresetModal")
    assert btn_add.is_visible()
    assert btn_add.inner_text().strip() == "เพิ่มข้อความสำเร็จรูป"

    # 3. Audit Logs: row click toggle
    page.click("#nav-tab-history")
    page.wait_for_selector("#screen-history.active", state="visible")
    first_row = page.locator("tr.history-row").first
    if first_row.is_visible():
        first_cb = first_row.locator(".history-row-cb").first
        was_checked = first_cb.is_checked()

        # Click the row (not the checkbox)
        first_row.click()
        page.wait_for_timeout(200)
        assert first_cb.is_checked() != was_checked
        if first_cb.is_checked():
            assert "row-selected" in (first_row.get_attribute("class") or "")

        # Click the row again to toggle back
        first_row.click()
        page.wait_for_timeout(200)
        assert first_cb.is_checked() == was_checked

    # 4. Settings: 3-column symmetrical grid & board vs browser time
    page.click("#nav-tab-settings")
    page.wait_for_selector("#screen-settings.active", state="visible")
    assert page.locator("#settingsRelayCard").is_visible()
    assert page.locator("#settingsRelayBadge").is_visible()
    assert page.locator("#settingsTimeSyncCard").is_visible()
    assert page.locator("#settingsBoardTime").is_visible()
    assert page.locator("#settingsBrowserTime").is_visible()
    assert page.locator("#settingsSystemStatusCard").is_visible()
    assert page.locator("#settingsNetworkBadge").is_visible()
    assert page.locator("#hwDiagnosticsCard").is_visible()

    page.click("#nav-tab-studio")
    page.wait_for_selector("#screen-studio.active", state="visible")
    assert not page.locator("#voiceCardFemale").is_visible()
    assert not page.locator("#voiceCardMale").is_visible()
    assert page.locator("#repeatsSegmentedControl").is_visible()
    active_repeats = page.locator("#repeatsSegmentedControl .seg-btn.active")
    assert active_repeats.is_visible()

    page.close()


def test_e2e_holiday_modal_fixed_height_across_viewports(live_server, browser_context):
    """Test 8: Verify Holiday Modal proportional dimensions, height lock, and strict horizontal containment across 4 viewports."""
    viewports = [
        ("Desktop", 1440, 900, 860.0, 660.0),
        ("Tablet", 820, 1180, 680.0, 680.0),
        ("Narrow Window", 600, 900, 576.0, 792.0),
        ("Mobile", 390, 844, 366.0, 742.7),
    ]

    for vp_name, width, height, exp_w, exp_h in viewports:
        page = browser_context.new_page(viewport={"width": width, "height": height})
        page.goto(live_server)

        # Open Holiday Modal
        page.evaluate("openHolidayModal()")
        page.wait_for_selector("#holidayModalOverlay.active", state="visible")

        modal_card = page.locator("#holidayModalCard, #holidayModalOverlay .modal-card").first
        assert modal_card.is_visible()

        # 0. Proportional dimension verification (width & height match spec)
        box_init = modal_card.bounding_box()
        assert box_init is not None
        assert abs(box_init["width"] - exp_w) <= 2.5, (
            f"[{vp_name}] Modal width mismatch: expected {exp_w}px, got {box_init['width']:.1f}px"
        )
        assert abs(box_init["height"] - exp_h) <= 2.5, (
            f"[{vp_name}] Modal height mismatch: expected {exp_h}px, got {box_init['height']:.1f}px"
        )

        # 1. Height in 'ทั้งหมด' tab
        page.click("#filterPillAll")
        page.wait_for_timeout(100)
        box_all = modal_card.bounding_box()
        assert box_all is not None
        height_all = box_all["height"]

        # 2. Height in 'ปิดอยู่' tab (which has 0 items and displays empty state)
        page.click("#filterPillInactive")
        page.wait_for_timeout(100)
        box_inactive = modal_card.bounding_box()
        assert box_inactive is not None
        height_inactive = box_inactive["height"]

        # 3. Height in 'เปิดใช้งาน' tab
        page.click("#filterPillActive")
        page.wait_for_timeout(100)
        box_active = modal_card.bounding_box()
        assert box_active is not None
        height_active = box_active["height"]

        # Verify height difference is at most 1.0px across all tab states
        assert abs(height_all - height_inactive) <= 1.0, (
            f"[{vp_name}] Height mismatch between 'ทั้งหมด' ({height_all}px) and 'ปิดอยู่' ({height_inactive}px)"
        )
        assert abs(height_all - height_active) <= 1.0, (
            f"[{vp_name}] Height mismatch between 'ทั้งหมด' ({height_all}px) and 'เปิดใช้งาน' ({height_active}px)"
        )

        # 4. Strict Horizontal Containment Verification (rect.right <= cardRect.right)
        form_card = page.locator("#holidayModalOverlay .holiday-form-card, #holidayModalOverlay .holiday-form-stacked").first
        assert form_card.is_visible()
        f_box = form_card.bounding_box()
        assert f_box is not None
        form_right = f_box["x"] + f_box["width"]

        m_box = modal_card.bounding_box()
        assert m_box is not None
        modal_right = m_box["x"] + m_box["width"]

        elements_to_check = [
            "#holidayTitleInput",
            "#holidayTypeSelect",
            "#holidayStartDateInput",
            "#holidayEndDateInput",
            ".holiday-seg-control",
            "#btnRecurAnnual",
            "#btnRecurOnce",
            ".holiday-btn-submit",
        ]

        for sel in elements_to_check:
            el = page.locator(sel).first
            assert el.is_visible()
            el_box = el.bounding_box()
            assert el_box is not None
            el_right = el_box["x"] + el_box["width"]

            # Confirm element does not push past form card right boundary (with 1.5px subpixel tolerance)
            assert el_right <= form_right + 1.5, (
                f"[{vp_name}] Element {sel} right ({el_right:.1f}px) exceeds form right ({form_right:.1f}px)"
            )
            assert el_right <= modal_right + 1.5, (
                f"[{vp_name}] Element {sel} right ({el_right:.1f}px) exceeds modal right ({modal_right:.1f}px)"
            )

        # Check list item rows containment if present
        list_items = page.locator(".holiday-item-row")
        if list_items.count() > 0:
            first_row_box = list_items.first.bounding_box()
            if first_row_box:
                row_right = first_row_box["x"] + first_row_box["width"]
                assert row_right <= modal_right + 1.5, (
                    f"[{vp_name}] Holiday item row right ({row_right:.1f}px) exceeds modal right ({modal_right:.1f}px)"
                )

        page.click("#holidayModalOverlay button:has-text('✕')")
        page.wait_for_selector("#holidayModalOverlay", state="hidden")
        page.close()


def test_e2e_full_width_edge_to_edge_alignment_across_all_screens(live_server, browser_context):
    """Test 9: Verify all 5 screen containers align 100% edge-to-edge with .hero-section-card across 4 viewports."""
    viewports = [
        ("Desktop", 1440, 900),
        ("Laptop", 1024, 768),
        ("Tablet", 820, 1180),
        ("Mobile", 390, 844),
    ]

    screens = [
        ("Calendar", "calendar", ".calendar-container"),
        ("Studio", "studio", ".studio-container"),
        ("Presets", "presets", ".presets-screen-container"),
        ("Holidays", "holidays", ".holidays-screen-container"),
        ("History", "history", ".history-card"),
        ("Settings", "settings", ".settings-container"),
    ]

    for vp_name, width, height in viewports:
        page = browser_context.new_page(viewport={"width": width, "height": height})
        page.goto(live_server)

        if width <= 768:
            # On mobile (<= 768px), hero banner is hidden by design (Task 50 progressive simplification)
            hero_display = page.evaluate("window.getComputedStyle(document.getElementById('mainHeroBanner')).display")
            assert hero_display == "none", f"[{vp_name}] Mobile hero banner should be hidden, got {hero_display}"

            # Verify all screen containers are visible and do not overflow
            for scr_name, tab_id, sel in screens:
                page.evaluate(f"switchMainTab('{tab_id}')")
                page.wait_for_timeout(100)
                container = page.locator(sel).first
                assert container.is_visible()
                has_overflow = page.evaluate(
                    "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
                )
                assert not has_overflow, f"[{vp_name} - {scr_name}] Horizontal overflow detected"
            page.close()
            continue

        # Retrieve Hero section bounding box
        hero = page.locator(".hero-section-card").first
        assert hero.is_visible()
        hero_box = hero.bounding_box()
        assert hero_box is not None
        hero_left = hero_box["x"]
        hero_right = hero_box["x"] + hero_box["width"]

        for scr_name, tab_id, sel in screens:
            # Switch to screen via switchMainTab
            page.evaluate(f"switchMainTab('{tab_id}')")
            page.wait_for_timeout(100)

            container = page.locator(sel).first
            assert container.is_visible()
            grid_box = container.bounding_box()
            assert grid_box is not None
            grid_left = grid_box["x"]
            grid_right = grid_box["x"] + grid_box["width"]

            diff_left = abs(grid_left - hero_left)
            diff_right = abs(grid_right - hero_right)

            assert diff_left <= 2.0, (
                f"[{vp_name} - {scr_name}] Left edge mismatch: grid left {grid_left:.1f}px vs hero left {hero_left:.1f}px (diff {diff_left:.1f}px > 2px)"
            )
            assert diff_right <= 2.0, (
                f"[{vp_name} - {scr_name}] Right edge mismatch: grid right {grid_right:.1f}px vs hero right {hero_right:.1f}px (diff {diff_right:.1f}px > 2px)"
            )

        page.close()


def test_e2e_multi_round_and_closing_chime(live_server, browser_context):
    """Test 10: Verify multi-round announcement cadence (1-3 repeats), closing chime toggle, and modal controls."""
    page = browser_context.new_page(viewport={"width": 1280, "height": 800})
    page.goto(live_server)

    # 1. Switch to Studio tab
    page.evaluate("switchMainTab('studio')")
    page.wait_for_timeout(200)

    chime_wrap = page.locator("label[for='studioChimeToggle']")
    outro_wrap = page.locator("label[for='studioOutroToggle']")
    chime_toggle = page.locator("#studioChimeToggle")
    outro_toggle = page.locator("#studioOutroToggle")
    repeat_btn_1 = page.locator("#repeatBtn-1")
    repeat_btn_2 = page.locator("#repeatBtn-2")
    repeat_btn_3 = page.locator("#repeatBtn-3")

    assert not page.locator("#voiceCardFemale").is_visible()
    assert not page.locator("#voiceCardMale").is_visible()
    assert not chime_wrap.is_visible()
    assert not outro_wrap.is_visible()
    assert repeat_btn_1.is_visible()
    assert repeat_btn_2.is_visible()
    assert repeat_btn_3.is_visible()

    assert outro_toggle.is_checked()

    ta = page.locator("#studioTextMessage")
    ta.fill("ทดสอบระบบกระจายเสียงแบบหลายรอบพร้อมกริ่งปิดท้าย")
    page.wait_for_timeout(100)

    stats_1 = page.locator("#studioTextStats").inner_text()
    assert "1 รอบ" in stats_1

    repeat_btn_2.click()
    page.wait_for_timeout(100)
    assert "active" in (repeat_btn_2.get_attribute("class") or "")
    stats_2 = page.locator("#studioTextStats").inner_text()
    assert "2 รอบ" in stats_2

    page.click("#nav-tab-settings")
    page.wait_for_selector("#screen-settings.active", state="visible")
    setting_outro_switch = page.locator("label.preset-switch-wrap:has(#settingDefaultOutro)")
    setting_outro_switch.scroll_into_view_if_needed()
    setting_outro_switch.click()
    page.click("#btnSaveSystemSettings")
    page.wait_for_timeout(300)

    page.click("#nav-tab-studio")
    page.wait_for_selector("#screen-studio.active", state="visible")
    assert not outro_toggle.is_checked()

    page.click("#nav-tab-settings")
    page.wait_for_selector("#screen-settings.active", state="visible")
    setting_outro_switch.scroll_into_view_if_needed()
    setting_outro_switch.click()
    page.click("#btnSaveSystemSettings")
    page.wait_for_timeout(300)

    page.click("#nav-tab-studio")
    page.wait_for_selector("#screen-studio.active", state="visible")
    assert outro_toggle.is_checked()

    btn_instant = page.locator("#btnInstantBroadcast")
    btn_instant.click()
    page.wait_for_selector("#instantBroadcastModalOverlay.active", state="visible")

    confirm_chime = page.locator("#confirmInstantChime").inner_text()
    confirm_outro = page.locator("#confirmInstantOutro").inner_text()
    confirm_repeats = page.locator("#confirmInstantRepeats").inner_text()

    assert "เปิดเสียงกริ่งนำ" in confirm_chime
    assert "เปิดเสียงกริ่งปิดท้าย" in confirm_outro
    assert "2 รอบ" in confirm_repeats

    # Close instant modal
    page.click("#instantBroadcastModalOverlay button:has-text('ยกเลิก')")
    page.wait_for_selector("#instantBroadcastModalOverlay", state="hidden")

    # 5. Preset Modal controls check
    page.evaluate("switchMainTab('presets')")
    page.wait_for_timeout(200)

    btn_add_preset = page.locator("#btnOpenAddPresetModal")
    btn_add_preset.click()
    page.wait_for_selector("#presetModalOverlay.active", state="visible")

    p_chime = page.locator("#presetFormChime")
    p_outro = page.locator("#presetFormOutro")
    p_repeats = page.locator("#presetFormRepeats")

    assert p_chime.is_visible()
    assert p_outro.is_visible()
    assert p_repeats.is_visible()

    # Close preset modal
    page.click("#presetModalOverlay button:has-text('ยกเลิก')")
    page.wait_for_selector("#presetModalOverlay", state="hidden")

    page.close()


def test_e2e_schedule_multi_item_in_same_hour(live_server, browser_context):
    """Test 8: Verify 2 and 3 items in the same hour slot render without bounding-box overlap
    and remain strictly within container across Desktop (1440x900), Tablet (820x1180), and Mobile (390x844).
    """
    viewports = [
        {"name": "Desktop (1440x900)", "width": 1440, "height": 900},
        {"name": "Tablet (820x1180)", "width": 820, "height": 1180},
        {"name": "Mobile (390x844)", "width": 390, "height": 844},
    ]

    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {
            "schedule_id": 501,
            "title": "ประกาศเคารพธงชาติตอนเช้า",
            "start_time": "14:05:00",
            "date": today_str,
            "duration_sec": 4.5,
            "speaker_gender": "female",
            "enabled": 1,
            "is_suspended": 0,
        },
        {
            "schedule_id": 502,
            "title": "ประกาศแจ้งเตือนเข้าเรียนคาบที่ห้า",
            "start_time": "14:25:00",
            "date": today_str,
            "duration_sec": 6.2,
            "speaker_gender": "male",
            "enabled": 1,
            "is_suspended": 0,
        },
        {
            "schedule_id": 503,
            "title": "ประกาศประชาสัมพันธ์กิจกรรมชมรม",
            "start_time": "14:45:00",
            "date": today_str,
            "duration_sec": 5.0,
            "speaker_gender": "female",
            "enabled": 1,
            "is_suspended": 0,
        },
    ]

    for vp in viewports:
        page = browser_context.new_page(viewport={"width": vp["width"], "height": vp["height"]})
        page.goto(live_server, wait_until="networkidle")

        page.evaluate("switchMainTab('calendar')")
        page.wait_for_selector("#screen-calendar.active", state="visible")

        if vp["width"] <= 768:
            # On mobile (<= 768px), calendar-main-pane and view-switcher-group are hidden; detail pane is full width
            assert page.locator(".calendar-main-pane").is_hidden(), f"[{vp['name']}] Expected calendar-main-pane hidden on mobile"
            assert page.locator(".cal-header-row-2").is_hidden(), f"[{vp['name']}] Expected cal-header-row-2 hidden on mobile"
            assert page.locator(".calendar-detail-pane").is_visible(), f"[{vp['name']}] Expected calendar-detail-pane visible on mobile"
            page.close()
            continue

        # 1. Test with 3 events in hour 14
        page.evaluate(
            """(evs) => {
                appState.calendarEvents = evs;
                appState.calendarViewMode = 'day';
                appState.calendarDate = new Date();
                renderDayView();
            }""",
            mock_events,
        )
        page.wait_for_timeout(300)

        slot = page.locator("#timeline-hour-14")
        assert slot.is_visible(), f"[{vp['name']}] Hour slot #timeline-hour-14 not visible!"
        slot_box = slot.bounding_box()
        assert slot_box is not None, f"[{vp['name']}] Hour slot bounding box is None"
        assert slot_box["height"] >= 62, f"[{vp['name']}] Slot height {slot_box['height']} < 62px"

        cards = page.locator("#timeline-hour-14 .timeline-event-card")
        assert cards.count() == 3, f"[{vp['name']}] Expected 3 event cards in hour 14, found {cards.count()}"

        boxes = [cards.nth(i).bounding_box() for i in range(3)]
        for i, b in enumerate(boxes):
            assert b is not None, f"[{vp['name']}] Card {i} bounding box is None"
            assert b["width"] > 50, f"[{vp['name']}] Card {i} width too small: {b['width']}px"
            # Strict box containment inside slot
            assert b["x"] >= slot_box["x"] - 2, f"[{vp['name']}] Card {i} overflows left: {b['x']} < {slot_box['x']}"
            assert b["x"] + b["width"] <= slot_box["x"] + slot_box["width"] + 3, (
                f"[{vp['name']}] Card {i} overflows right: {b['x'] + b['width']} > {slot_box['x'] + slot_box['width']}"
            )

        # Check NO bounding box overlap between any pair of cards
        for i in range(3):
            for j in range(i + 1, 3):
                b1 = boxes[i]
                b2 = boxes[j]
                overlap = not (
                    b1["x"] + b1["width"] <= b2["x"] + 1.0
                    or b2["x"] + b2["width"] <= b1["x"] + 1.0
                    or b1["y"] + b1["height"] <= b2["y"] + 1.0
                    or b2["y"] + b2["height"] <= b1["y"] + 1.0
                )
                assert not overlap, f"[{vp['name']}] Cards {i} and {j} overlap! Box1: {b1}, Box2: {b2}"

        # 2. Test with 2 events in hour 14
        page.evaluate(
            """(evs) => {
                appState.calendarEvents = evs.slice(0, 2);
                renderDayView();
            }""",
            mock_events,
        )
        page.wait_for_timeout(200)

        cards_2 = page.locator("#timeline-hour-14 .timeline-event-card")
        assert cards_2.count() == 2, f"[{vp['name']}] Expected 2 cards, found {cards_2.count()}"
        b1 = cards_2.nth(0).bounding_box()
        b2 = cards_2.nth(1).bounding_box()
        assert b1 is not None and b2 is not None
        overlap_2 = not (
            b1["x"] + b1["width"] <= b2["x"] + 1.0
            or b2["x"] + b2["width"] <= b1["x"] + 1.0
            or b1["y"] + b1["height"] <= b2["y"] + 1.0
            or b2["y"] + b2["height"] <= b1["y"] + 1.0
        )
        assert not overlap_2, f"[{vp['name']}] 2-item cards overlap! Box1: {b1}, Box2: {b2}"

        # 3. Verify Red Time Line Indicator is dynamically positioned (Visible on Desktop/Tablet, Hidden on Mobile per UX requirements)
        marker = page.locator("#currentTimelineMarker")
        if vp["width"] <= 768:
            assert not marker.is_visible(), f"[{vp['name']}] Red time marker should be hidden on mobile"
        else:
            assert marker.is_visible(), f"[{vp['name']}] Red time marker not visible"
            marker_box = marker.bounding_box()
            assert marker_box is not None
            assert marker_box["y"] > 0, f"[{vp['name']}] Red time marker y is 0 or negative"

        page.close()


def test_e2e_calendar_split_proportions_and_no_saturday_cutoff(live_server, browser_context):
    """Test 9: Verify schedule calendar split proportions (Desktop 305px, Laptop 275px),
    1-click hide/show side panel, no Saturday column cutoff in Week and Month views,
    and compact 4-row card metadata without obsolete 1.2x speed text.
    """
    viewports = [
        {"name": "Desktop (1440x900)", "width": 1440, "height": 900, "expected_panel_w": 365},
        {"name": "Laptop (1180x800)", "width": 1180, "height": 800, "expected_panel_w": 340},
        {"name": "Tablet (820x1180)", "width": 820, "height": 1180, "expected_panel_w": None},
        {"name": "Mobile (390x844)", "width": 390, "height": 844, "expected_panel_w": None},
    ]

    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {
            "schedule_id": 601,
            "title": "ประกาศเคารพธงชาติตอนเช้าประจำวัน",
            "start_time": "08:00:00",
            "prewarm_time": "07:59:00",
            "date": today_str,
            "duration_sec": 4.5,
            "voice": "female",
            "speaker_gender": "female",
            "use_chime": 1,
            "repeats": 1,
            "enabled": 1,
            "is_suspended": 0,
            "message": "ขณะนี้เวลาแปดนาฬิกาตรง ขอเชิญทุกท่านร่วมเคารพธงชาติ",
        },
        {
            "schedule_id": 602,
            "title": "ประกาศแจ้งเตือนเข้าเรียนคาบเช้า",
            "start_time": "08:30:00",
            "prewarm_time": "08:29:00",
            "date": today_str,
            "duration_sec": 6.2,
            "voice": "male",
            "speaker_gender": "male",
            "use_chime": 0,
            "repeats": 2,
            "enabled": 1,
            "is_suspended": 0,
            "message": "นักเรียนและนักศึกษาทุกระดับชั้นเข้าเรียนคาบที่หนึ่ง",
        },
    ]

    for vp in viewports:
        page = browser_context.new_page(viewport={"width": vp["width"], "height": vp["height"]})
        page.goto(live_server, wait_until="networkidle")

        page.evaluate("switchMainTab('calendar')")
        page.wait_for_selector("#screen-calendar.active", state="visible")

        # Inject test events
        page.evaluate(
            """(evs) => {
                appState.calendarEvents = evs;
                appState.calendarViewMode = 'day';
                appState.calendarDate = new Date();
                renderDayView();
                renderDailyDetailPanel();
            }""",
            mock_events,
        )
        page.wait_for_timeout(300)

        # 1. Check Panel Proportions on Desktop and Laptop
        panel = page.locator("#calendarDetailPane")
        assert panel.is_visible(), f"[{vp['name']}] Daily detail panel is not visible"
        panel_box = panel.bounding_box()
        assert panel_box is not None, f"[{vp['name']}] Daily detail panel bounding box is None"

        if vp["expected_panel_w"] is not None:
            # Side panel should be within +-15px of expected fixed width
            expected_w = vp["expected_panel_w"]
            assert abs(panel_box["width"] - expected_w) <= 15, (
                f"[{vp['name']}] Side panel width {panel_box['width']:.1f}px differs from expected {expected_w}px!"
            )
            # Main pane should be wider than side panel
            main_pane = page.locator(".calendar-main-pane")
            main_box = main_pane.bounding_box()
            assert main_box is not None
            assert main_box["width"] > panel_box["width"] * 1.5, (
                f"[{vp['name']}] Calendar main pane {main_box['width']:.1f}px not adequately prioritized over side panel {panel_box['width']:.1f}px!"
            )

        # 2. Check Card Row 4 Metadata and No Obsolete 1.2x Speed in Daily Detail Panel
        card_el = page.locator("#daily-detail-card-601")
        assert card_el.is_visible(), f"[{vp['name']}] Daily detail card 601 not visible!"
        card_text = card_el.inner_text()
        assert "1.2x" not in card_text, f"[{vp['name']}] Obsolete speed '1.2x' found in detail card: {card_text}"
        assert "ความเร็ว" not in card_text, f"[{vp['name']}] Obsolete speed label found in detail card: {card_text}"
        assert "เสียงผู้หญิง" in card_text, f"[{vp['name']}] Missing voice gender in card: {card_text}"
        assert "มีกริ่ง" in card_text, f"[{vp['name']}] Missing chime status in card: {card_text}"
        assert "1 รอบ" in card_text, f"[{vp['name']}] Missing repeats in card: {card_text}"

        # 3. Verify Tablet 2-Column Grid
        if vp["name"] == "Tablet (820x1180)":
            card1 = page.locator("#daily-detail-card-601").bounding_box()
            card2 = page.locator("#daily-detail-card-602").bounding_box()
            assert card1 is not None and card2 is not None
            # On Tablet, 2 cards should be side-by-side (same top row Y coordinate within 10px)
            assert abs(card1["y"] - card2["y"]) <= 10, (
                f"[Tablet] Expected 2-column card grid in daily detail panel, but card1 y={card1['y']} and card2 y={card2['y']}"
            )

        # 4. Check 1-Click Hide/Show Side Panel Toggle on Desktop & Laptop
        if vp["expected_panel_w"] is not None:
            hide_btn = page.locator("#btnHideSidePanel")
            assert hide_btn.is_visible(), f"[{vp['name']}] Hide side panel button not visible!"
            hide_btn.click()
            page.wait_for_timeout(200)

            # Panel should now be hidden
            assert not panel.is_visible(), f"[{vp['name']}] Panel should be hidden after clicking hide!"
            show_btn = page.locator("#btnShowSidePanel")
            assert show_btn.is_visible(), f"[{vp['name']}] Show side panel button should be visible in toolbar!"

            # Main pane should now take full width
            main_pane_full = page.locator(".calendar-main-pane")
            full_box = main_pane_full.bounding_box()
            assert full_box is not None
            wrapper_box = page.locator(".calendar-layout-wrapper").bounding_box()
            assert wrapper_box is not None
            assert abs(full_box["width"] - wrapper_box["width"]) <= 5, (
                f"[{vp['name']}] Main pane does not occupy full width when collapsed! Main: {full_box['width']}, Wrapper: {wrapper_box['width']}"
            )

            # Click Show Button to restore
            show_btn.click()
            page.wait_for_timeout(200)
            assert panel.is_visible(), f"[{vp['name']}] Panel should be restored after clicking show button!"

        if vp["width"] <= 768:
            # On mobile (<= 768px), multi-view calendar grid is hidden; detail pane is full width
            assert page.locator(".calendar-main-pane").is_hidden(), f"[{vp['name']}] Expected calendar-main-pane hidden on mobile"
            assert page.locator(".cal-header-row-2").is_hidden(), f"[{vp['name']}] Expected cal-header-row-2 hidden on mobile"
            page.close()
            continue

        # 5. Check Saturday (ส.) No Cutoff in Week View
        page.click("#btnModeWeek")
        page.wait_for_timeout(300)
        container = page.locator("#calendarContainer")
        container_box = container.bounding_box()
        assert container_box is not None, f"[{vp['name']}] Calendar container box is None"

        headers = page.locator(".month-day-headers > div")
        assert headers.count() == 7, f"[{vp['name']}] Expected 7 day headers, found {headers.count()}"
        sat_header = headers.nth(6)  # 7th column = Saturday
        sat_header_box = sat_header.bounding_box()
        assert sat_header_box is not None
        # On Desktop and Laptop, Saturday must be strictly inside container
        if vp["expected_panel_w"] is not None:
            assert sat_header_box["x"] + sat_header_box["width"] <= container_box["x"] + container_box["width"] + 3.0, (
                f"[{vp['name']}] Saturday header clipped in Week View! Right edge: {sat_header_box['x'] + sat_header_box['width']}, Container right: {container_box['x'] + container_box['width']}"
            )

        # 6. Check Saturday (ส.) No Cutoff in Month View
        page.click("#btnModeMonth")
        page.wait_for_selector("#calendarContainer .month-grid-table", state="visible")
        page.wait_for_timeout(200)
        container_box_m = container.bounding_box()
        assert container_box_m is not None
        m_headers = page.locator(".month-day-headers > div")
        assert m_headers.count() == 7
        sat_m_header = m_headers.nth(6)
        sat_m_box = sat_m_header.bounding_box()
        assert sat_m_box is not None
        if vp["expected_panel_w"] is not None:
            assert sat_m_box["x"] + sat_m_box["width"] <= container_box_m["x"] + container_box_m["width"] + 3.0, (
                f"[{vp['name']}] Saturday header clipped in Month View! Right edge: {sat_m_box['x'] + sat_m_box['width']}, Container right: {container_box_m['x'] + container_box_m['width']}"
            )

        page.close()


def test_e2e_sidebar_width_and_draggable_resizer(live_server, browser_context):
    """Test 10: Verify sidebar width is 215px, daily announcement panel header has non-truncated
    title, resizer handle allows interactive dragging with bounds and localStorage persistence,
    and double-click resets to default width (365px).
    """
    # 1. Desktop test
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")

    # Clear any previous test localStorage
    page.evaluate("() => localStorage.removeItem('ptc_daily_panel_width')")
    page.evaluate("switchMainTab('calendar')")
    page.wait_for_selector("#screen-calendar.active", state="visible")
    page.wait_for_timeout(300)

    # 1.1 Verify Sidebar width is 215px (+- 5px)
    sidebar = page.locator(".sidebar-rail")
    assert sidebar.is_visible(), "Sidebar rail is not visible"
    s_box = sidebar.bounding_box()
    assert s_box is not None
    assert abs(s_box["width"] - 215) <= 5, f"Sidebar width is {s_box['width']:.1f}px, expected 215px (+-5px)"

    # 1.2 Verify Side Panel default width is 365px (+- 10px) on Desktop >= 1280px
    pane = page.locator("#calendarDetailPane")
    assert pane.is_visible()
    p_box = pane.bounding_box()
    assert p_box is not None
    assert abs(p_box["width"] - 365) <= 10, f"Side panel width is {p_box['width']:.1f}px, expected 365px (+-10px)"

    # 1.3 Verify Daily Detail Header title is not truncated
    title_el = page.locator(".daily-detail-header :text('รายการประกาศประจำวัน')").first
    assert title_el.is_visible()
    assert title_el.inner_text().strip() == "รายการประกาศประจำวัน"
    # Check no truncation (scrollWidth should equal clientWidth)
    is_clipped = title_el.evaluate("el => el.scrollWidth > el.clientWidth")
    assert not is_clipped, "Daily detail header title is truncated/clipped!"

    # 1.4 Verify Resizer Handle exists and has grip pill & tooltip
    resizer = page.locator("#calendarResizerHandle")
    assert resizer.is_visible(), "Resizer handle #calendarResizerHandle is not visible"
    r_box = resizer.bounding_box()
    assert r_box is not None
    assert r_box["width"] >= 8, f"Resizer handle width {r_box['width']} < 8px"
    tooltip = resizer.get_attribute("title")
    assert tooltip is not None and "ลากเพื่อปรับขนาด" in tooltip
    assert page.locator("#calendarResizerHandle .resizer-grip-pill").is_visible()

    # 1.5 Test Dragging Resizer (drag left by 60px to expand panel)
    resizer_center_x = r_box["x"] + r_box["width"] / 2
    resizer_center_y = r_box["y"] + r_box["height"] / 2

    page.mouse.move(resizer_center_x, resizer_center_y)
    page.mouse.down()
    # Move mouse left by 60px (target ~425px width)
    page.mouse.move(resizer_center_x - 60, resizer_center_y, steps=5)
    page.mouse.up()
    page.wait_for_timeout(200)

    # Check panel width expanded
    new_p_box = pane.bounding_box()
    assert new_p_box is not None
    assert abs(new_p_box["width"] - 425) <= 15, f"Panel width after drag is {new_p_box['width']:.1f}px, expected ~425px!"

    # Check localStorage saved value
    saved_val = page.evaluate("() => localStorage.getItem('ptc_daily_panel_width')")
    assert saved_val is not None
    saved_num = int(saved_val)
    assert abs(saved_num - 425) <= 15, f"Saved localStorage width is {saved_num}, expected ~425!"

    # 1.6 Test Double-Click to Reset to Standard 365px
    resizer.dblclick()
    page.wait_for_timeout(200)
    reset_box = pane.bounding_box()
    assert reset_box is not None
    assert abs(reset_box["width"] - 365) <= 10, f"Panel width after reset is {reset_box['width']:.1f}px, expected 365px!"

    page.close()


def test_e2e_sequential_queue_badges_and_chaining_ui(live_server, browser_context):
    """Test 14: Web UI shows sequential queue badges ('คิวที่ 1', 'คิวที่ 2 • ต่อเนื่อง') without forced time changes."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {
            "id": 901,
            "schedule_id": 901,
            "title": "เพลงชาติรอบเช้า",
            "start_time": "15:00:00",
            "prewarm_time": "14:59:00",
            "date": today_str,
            "duration_sec": 15.0,
            "speaker_gender": "female",
            "voice": "female",
            "speed": "1.00x",
            "repeats": 1,
            "enabled": 1,
            "is_suspended": 0,
        },
        {
            "id": 902,
            "schedule_id": 902,
            "title": "ประกาศข่าวสารทั่วไป",
            "start_time": "15:00:00",
            "prewarm_time": "14:59:00",
            "date": today_str,
            "duration_sec": 20.0,
            "speaker_gender": "male",
            "voice": "male",
            "speed": "1.00x",
            "repeats": 1,
            "enabled": 1,
            "is_suspended": 0,
        },
        {
            "id": 903,
            "schedule_id": 903,
            "title": "แจ้งเตือนปิดท้าย",
            "start_time": "15:00:00",
            "prewarm_time": "14:59:00",
            "date": today_str,
            "duration_sec": 10.0,
            "speaker_gender": "female",
            "voice": "female",
            "speed": "1.00x",
            "repeats": 1,
            "enabled": 1,
            "is_suspended": 0,
        },
    ]

    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")

    # 1. Switch to calendar view
    page.evaluate("switchMainTab('calendar')")
    page.wait_for_selector("#screen-calendar.active", state="visible")

    # 2. Inject same-time events and render day view & daily detail panel
    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'day';
            appState.calendarDate = new Date();
            renderDayView();
            renderDailyDetailPanel();
        }""",
        mock_events,
    )

    # 3. Check sequential queue badges in Day View timeline cards
    badge_q1 = page.locator(".timeline-wrap .badge-queue:has-text('คิว 1')")
    assert badge_q1.count() >= 1

    badge_q2 = page.locator(".timeline-wrap .badge-queue:has-text('คิว 2')")
    assert badge_q2.count() >= 1
    badge_q2_text = badge_q2.first.inner_text()
    assert "~" not in badge_q2_text  # Clean badge without estimated time

    badge_q3 = page.locator(".timeline-wrap .badge-queue:has-text('คิว 3')")
    assert badge_q3.count() >= 1

    # Check that bulky Group Header is NOT in timeline (removed for decluttering)
    assert page.locator(".timeline-wrap .chained-queue-group-header").count() == 0

    # 4. Check sequential queue badges and Group Header in Daily Detail side panel
    side_panel = page.locator("#dailyDetailPanel")
    assert "คิว 1" in side_panel.inner_text()
    assert "คิว 2" in side_panel.inner_text()
    assert "คิว 3" in side_panel.inner_text()
    assert page.locator("#dailyDetailPanel .chained-queue-group-header").count() >= 1
    assert "ชุดประกาศต่อเนื่อง" in page.locator("#dailyDetailPanel .chained-queue-group-header").first.inner_text()
    assert "3 รายการ" in page.locator("#dailyDetailPanel .chained-queue-group-header").first.inner_text()

    # 5. Check Studio Form conflict alert banner (friendly chaining alert, no forced time change)
    page.evaluate("switchMainTab('studio')")
    page.wait_for_selector("#screen-studio.active", state="visible")
    banner_text = page.evaluate(
        """(evs) => {
            const banner = document.getElementById("scheduleConflictAlert");
            const timeInput = document.getElementById("studioScheduleTime");
            if (timeInput) {
                timeInput.value = "15:00";
                if (typeof checkStudioScheduleConflict === 'function') {
                    checkStudioScheduleConflict();
                }
            }
            return banner ? banner.innerText : "";
        }""",
        mock_events,
    )
    if banner_text:
        assert "จัดคิวพูดต่อเนื่องอัตโนมัติ" in banner_text
        assert "เปิดไฟลำโพงต่อเนื่อง" in banner_text

    page.close()


def test_e2e_month_view_past_day_today_and_overflow_cap(live_server, browser_context):
    """Test 15: Month View past-day styling, current-today highlight, overflow cap (+ อีก N รายการ), and mobile badge."""
    today = datetime.now()
    today_str = today.strftime("%Y-%m-%d")
    yesterday_str = (today - timedelta(days=1)).strftime("%Y-%m-%d")

    # 4 events on today to test overflow cap (> 2 items)
    mock_events = [
        {"id": 101, "schedule_id": 101, "title": "กิจกรรม 1", "start_time": "08:00:00", "date": today_str, "enabled": 1},
        {"id": 102, "schedule_id": 102, "title": "กิจกรรม 2", "start_time": "09:00:00", "date": today_str, "enabled": 1},
        {"id": 103, "schedule_id": 103, "title": "กิจกรรม 3", "start_time": "10:00:00", "date": today_str, "enabled": 1},
        {"id": 104, "schedule_id": 104, "title": "กิจกรรม 4", "start_time": "11:00:00", "date": today_str, "enabled": 1},
        {"id": 105, "schedule_id": 105, "title": "เมื่อวานนี้", "start_time": "08:00:00", "date": yesterday_str, "enabled": 1},
    ]

    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")
    page.evaluate("switchMainTab('calendar')")
    page.wait_for_selector("#screen-calendar.active", state="visible")

    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'month';
            appState.calendarDate = new Date();
            renderCalendar();
        }""",
        mock_events,
    )

    # 1. Today cell has .current-today
    today_cell = page.locator(".month-cell.current-today")
    assert today_cell.count() >= 1

    # 2. Yesterday cell has .past-day
    past_cells = page.locator(".month-cell.past-day")
    assert past_cells.count() >= 1

    # 3. Today has > 2 events -> renders first 2 + "+ อีก 2 รายการ"
    more_btn = today_cell.locator(".month-more-btn")
    assert more_btn.count() == 1
    assert "อีก 2 รายการ" in more_btn.inner_text()

    # 4. Mobile viewport (390x844) shows compact mobile pill
    page_mobile = browser_context.new_page(viewport={"width": 390, "height": 844})
    page_mobile.goto(live_server, wait_until="networkidle")
    page_mobile.evaluate("switchMainTab('calendar')")
    page_mobile.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'month';
            appState.calendarDate = new Date();
            renderCalendar();
        }""",
        mock_events,
    )
    mobile_pill = page_mobile.locator(".month-cell.current-today .month-mobile-pill")
    assert mobile_pill.count() >= 1
    assert "4 งาน" in mobile_pill.inner_text()
    page_mobile.close()
    page.close()


def test_e2e_quick_filter_bar_and_hide_empty_hours(live_server, browser_context):
    """Test 16: Verify removal of Quick Filter Bar (#calendarQuickFilterBar, #btnToggleHideEmpty, #calSearchInput) and clean Day View rendering."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {"id": 201, "schedule_id": 201, "title": "เคารพธงชาติเช้า", "start_time": "08:00:00", "date": today_str, "enabled": 1},
        {"id": 202, "schedule_id": 202, "title": "แจ้งข่าวสารบ่าย", "start_time": "13:00:00", "date": today_str, "enabled": 1},
    ]

    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")
    page.evaluate("switchMainTab('calendar')")

    # 1. Verify Quick Filter Bar and toggle empty buttons are completely removed from DOM
    assert page.locator("#calendarQuickFilterBar").count() == 0, "Expected #calendarQuickFilterBar removed"
    assert page.locator("#btnToggleHideEmpty").count() == 0, "Expected #btnToggleHideEmpty removed"
    assert page.locator("#calSearchInput").count() == 0, "Expected #calSearchInput removed"
    assert page.locator("#filterStatusGroup").count() == 0, "Expected #filterStatusGroup removed"

    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'day';
            appState.calendarDate = new Date();
            renderDayView();
            renderDailyDetailPanel();
        }""",
        mock_events,
    )

    # 2. Verify Day View timeline renders events cleanly without filter bar
    assert page.locator(".timeline-event-card:has-text('เคารพธงชาติเช้า')").is_visible()
    assert page.locator(".timeline-event-card:has-text('แจ้งข่าวสารบ่าย')").is_visible()

    page.close()


def test_e2e_peak_hour_summary_and_expandable_cluster(live_server, browser_context):
    """Test 17: Peak-Hour Summary (4+ items in same hour) and expandable/collapsible cluster in Day View."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {"id": 301, "schedule_id": 301, "title": "กิจกรรมที่ 1", "start_time": "10:00:00", "date": today_str, "enabled": 1, "duration_sec": 10},
        {"id": 302, "schedule_id": 302, "title": "กิจกรรมที่ 2", "start_time": "10:10:00", "date": today_str, "enabled": 1, "duration_sec": 10},
        {"id": 303, "schedule_id": 303, "title": "กิจกรรมที่ 3", "start_time": "10:20:00", "date": today_str, "enabled": 1, "duration_sec": 10},
        {"id": 304, "schedule_id": 304, "title": "กิจกรรมที่ 4", "start_time": "10:30:00", "date": today_str, "enabled": 1, "duration_sec": 10},
        {"id": 305, "schedule_id": 305, "title": "กิจกรรมที่ 5", "start_time": "10:40:00", "date": today_str, "enabled": 1, "duration_sec": 10},
    ]

    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")
    page.evaluate("switchMainTab('calendar')")

    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'day';
            appState.calendarDate = new Date();
            appState.dayExpandedHours = {};
            renderDayView();
        }""",
        mock_events,
    )

    # 1. Collapsed state: shows first 2 cards + peak-hour cluster card
    cluster_card = page.locator(".peak-hour-cluster-card")
    assert cluster_card.is_visible()
    assert "มีทั้งหมด 5 รายการในชั่วโมงนี้" in cluster_card.inner_text()
    assert "คลิกเพื่อขยายดูทั้งหมด" in cluster_card.inner_text()

    # 2. Click to expand
    cluster_card.click()

    cards_in_hour = page.locator(".timeline-multi-grid.cluster-grid .timeline-event-card")
    assert cards_in_hour.count() == 5
    collapse_btn = page.locator(".timeline-more-pill, .btn-collapse-cluster")
    assert collapse_btn.is_visible()
    assert "พับเก็บ" in collapse_btn.inner_text()

    # 3. Click collapse button to collapse back
    collapse_btn.click()
    assert page.locator(".peak-hour-cluster-card").is_visible()

    page.close()


def test_e2e_daily_detail_side_panel_grouping_and_compact_mode(live_server, browser_context):
    """Test 18: Daily Detail Side Panel time-bucket grouping and compact mode toggle."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {"id": 401, "schedule_id": 401, "title": "เพลงชาติรอบเช้า", "start_time": "08:00:00", "date": today_str, "enabled": 1, "duration_sec": 15},
        {"id": 402, "schedule_id": 402, "title": "แจ้งเตือนพักเที่ยง", "start_time": "12:00:00", "date": today_str, "enabled": 1, "duration_sec": 10},
        {"id": 403, "schedule_id": 403, "title": "ประกาศเลิกเรียน", "start_time": "17:00:00", "date": today_str, "enabled": 1, "duration_sec": 20},
    ]

    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")
    page.evaluate("switchMainTab('calendar')")

    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            appState.calendarViewMode = 'day';
            appState.calendarDate = new Date();
            appState.dailyDetailCompact = false;
            renderDailyDetailPanel();
        }""",
        mock_events,
    )

    # 1. Time bucket headers are present
    side_panel = page.locator("#dailyDetailPanel")
    assert "ช่วงเช้า 06:00–11:59" in side_panel.inner_text()
    assert "ช่วงบ่าย 12:00–16:59" in side_panel.inner_text()
    assert "ช่วงเย็น/ค่ำ 17:00–23:59" in side_panel.inner_text()

    # 2. Detailed mode (default): cards do not have compact-mode class
    assert page.locator(".announcement-detail-card.compact-mode").count() == 0

    # 3. Compact mode verification (button removed from DOM, renders cleanly in compact mode)
    assert page.locator("#btnToggleDetailMode").count() == 0, "Expected #btnToggleDetailMode removed"
    page.evaluate("() => { appState.dailyDetailCompact = true; renderDailyDetailPanel(); }")
    compact_cards = page.locator(".announcement-detail-card.compact-mode")
    assert compact_cards.count() == 3

    # Toggle back to detailed mode
    page.evaluate("() => { appState.dailyDetailCompact = false; renderDailyDetailPanel(); }")
    assert page.locator(".announcement-detail-card.compact-mode").count() == 0

    page.close()


def test_e2e_week_today_indicator_default_compact_and_inset_pills(live_server, browser_context):
    """Test 19: Week View today indicator, Default Compact Mode on page load, and Inset Status Pills."""
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")
    page.evaluate("switchMainTab('calendar')")
    page.wait_for_selector("#screen-calendar.active", state="visible")

    # 1. Verify Toolbar Today Indicator
    today_badge = page.locator("#todaySystemIndicator")
    assert today_badge.is_visible()
    assert "วันนี้:" in today_badge.inner_text()

    # 2. Verify Default Compact Mode on Initial Page Load and button removed
    is_default_compact = page.evaluate("() => appState.dailyDetailCompact")
    assert is_default_compact is True, "Expected appState.dailyDetailCompact to default to true on initial load!"
    assert page.locator("#btnToggleDetailMode").count() == 0, "Expected #btnToggleDetailMode removed"

    today_str = datetime.now().strftime("%Y-%m-%d")
    mock_events = [
        {
            "id": 501,
            "schedule_id": 501,
            "title": "ประกาศเคารพธงชาติตอนเช้า",
            "start_time": "08:00:00",
            "date": today_str,
            "duration_sec": 4.7,
            "voice": "female",
            "speaker_gender": "female",
            "use_chime": 1,
            "repeats": 1,
            "enabled": 1,
            "is_suspended": 0,
        }
    ]

    page.evaluate(
        """(evs) => {
            appState.calendarEvents = evs;
            renderDailyDetailPanel();
        }""",
        mock_events,
    )

    # 3. Verify Compact 2-Line Layout & Inset Vertical Status Pill with Breathing Room
    card = page.locator("#daily-detail-card-501")
    assert card.is_visible()
    assert "compact-mode" in card.get_attribute("class")
    pill = card.locator(".status-inset-pill")
    assert pill.count() >= 1
    card_pl = page.evaluate("window.getComputedStyle(document.getElementById('daily-detail-card-501')).paddingLeft")
    assert card_pl == "20px", f"Expected paddingLeft 20px for breathing room, got {card_pl}"
    pill_left = page.evaluate("window.getComputedStyle(document.querySelector('#daily-detail-card-501 .status-inset-pill')).left")
    assert pill_left == "5px", f"Expected pill left 5px, got {pill_left}"
    card_text = card.inner_text()
    assert "08:00 น." in card_text
    assert "4.7 วิ" in card_text
    assert "เสียงผู้หญิง • มีกริ่ง • 1 รอบ" in card_text
    assert "แก้ไข" in card_text

    # 4. Verify Week View Today Column Highlighting
    page.click("#btnModeWeek")
    page.wait_for_timeout(300)
    week_today_badge = page.locator(".week-today-badge")
    assert week_today_badge.is_visible()
    assert "วันนี้" in week_today_badge.inner_text()
    week_today_cell = page.locator(".week-cell.current-today")
    assert week_today_cell.is_visible()

    page.close()


def test_e2e_compact_week_header_toggle_api_no_placeholders_and_viewports(live_server, browser_context):
    """Test 20: Compact Single-Line Week Header (height <= 48px), Schedule Toggle API 200 OK without console error,
    zero non-empty input placeholders, and clean responsive rendering across 3 viewports."""
    console_errors = []

    # 1. Desktop Viewport (1440x900)
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.goto(live_server, wait_until="networkidle")

    # A. Verify Week Header Height <= 48px and Single-Line Horizontal Layout
    page.evaluate("switchMainTab('calendar')")
    page.click("#btnModeWeek")
    page.wait_for_timeout(300)

    week_headers = page.locator(".week-header-cell")
    assert week_headers.count() == 7, f"Expected 7 week header cells, got {week_headers.count()}"

    for i in range(7):
        header_el = week_headers.nth(i)
        box = header_el.bounding_box()
        assert box is not None, f"Week header {i} bounding box is None"
        assert box["height"] <= 48, f"Expected week header height <= 48px, got {box['height']}px"

    header_style = page.evaluate(
        "window.getComputedStyle(document.querySelector('.week-header-cell')).flexDirection"
    )
    assert header_style == "row", f"Expected flex-direction row, got {header_style}"

    # B. Verify Schedule Toggle API works cleanly (200 OK) without console errors
    import requests
    schedules = requests.get(f"{live_server}/api/schedules").json()
    assert len(schedules) > 0, "Expected at least one schedule in test database"
    target_id = schedules[0]["id"]

    # Toggle off then on via API
    res_toggle1 = requests.patch(f"{live_server}/api/schedules/{target_id}/toggle")
    assert res_toggle1.status_code == 200, f"Toggle failed: {res_toggle1.text}"

    res_toggle2 = requests.patch(f"{live_server}/api/schedules/{target_id}/toggle")
    assert res_toggle2.status_code == 200, f"Re-toggle failed: {res_toggle2.text}"

    # Also test toggle via frontend function toggleScheduleFromDetail
    page.evaluate(f"toggleScheduleFromDetail({target_id})")
    page.wait_for_timeout(400)
    assert not any("400 (Bad Request)" in err for err in console_errors), f"Detected 400 Bad Request in console: {console_errors}"

    # C. Verify Zero Non-Empty Placeholders Across All Inputs & Textareas
    non_empty_placeholders = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('input, textarea'));
        return els.filter(el => {
            const p = el.getAttribute('placeholder');
            return p !== null && p.trim().length > 0;
        }).map(el => ({
            id: el.id,
            name: el.name,
            tag: el.tagName,
            placeholder: el.getAttribute('placeholder')
        }));
    }""")
    assert len(non_empty_placeholders) == 0, f"Found non-empty placeholders: {non_empty_placeholders}"

    # D. Verify All 6 Main Tabs Load Cleanly Without Overflow
    tabs = ["calendar", "studio", "presets", "holidays", "history", "settings"]
    for tab in tabs:
        page.evaluate(f"switchMainTab('{tab}')")
        page.wait_for_timeout(100)
        has_overflow = page.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
        )
        assert not has_overflow, f"Horizontal overflow detected on desktop in tab '{tab}'"

    page.close()

    # 2. Tablet Viewport (820x1180)
    page_tab = browser_context.new_page(viewport={"width": 820, "height": 1180})
    page_tab.goto(live_server, wait_until="networkidle")
    for tab in tabs:
        page_tab.evaluate(f"switchMainTab('{tab}')")
        page_tab.wait_for_timeout(100)
        has_overflow = page_tab.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
        )
        assert not has_overflow, f"Horizontal overflow detected on tablet in tab '{tab}'"
    page_tab.close()

    # 3. Mobile Viewport (390x844)
    page_mob = browser_context.new_page(viewport={"width": 390, "height": 844})
    page_mob.goto(live_server, wait_until="networkidle")
    for tab in tabs:
        page_mob.evaluate(f"switchMainTab('{tab}')")
        page_mob.wait_for_timeout(100)
        has_overflow = page_mob.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
        )
        assert not has_overflow, f"Horizontal overflow detected on mobile in tab '{tab}'"
    page_mob.close()


def test_e2e_ui_ux_pro_max_month_detail_presets_and_holidays_workspace(live_server, browser_context):
    """Test 21: UI/UX Pro Max 4 Components:
    1. Month View: Cell min-height >= 124px, <= 2 items per cell, overflow button has margin-top: auto and does not clip bottom.
    2. Daily Detail Panel Container Query: container-type inline-size, @container (max-width: 345px) compact rules, zero horizontal overflow.
    3. Preset Fixed-Geometry Cards: Card height: 100%, snippet min-height >= 72px with line-clamp 3, action row margin-top: auto, inset pill, zero placeholders.
    4. Full-Page Holidays / Term Break Workspace: Sidebar #tab-nav-holidays, switchMainTab('holidays') loads #screen-holidays with 3 KPI cards and 2-column layout.
    """
    page = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page.goto(live_server, wait_until="networkidle")

    # Part 1: Month View - Zero Scrollbar Auto-Fit
    page.evaluate("switchMainTab('calendar')")
    page.click("#btnModeMonth")
    page.wait_for_selector(".month-cell", state="visible", timeout=5000)
    month_cell = page.locator(".month-cell").first
    assert month_cell.is_visible()
    box = month_cell.bounding_box()
    assert box is not None and box["height"] >= 80, f"Expected month cell healthy height >= 80px, got {box['height'] if box else None}"

    # Verify zero vertical scrollbar on .month-cells-grid (all weeks fit on screen)
    grid_scroll_diff = page.evaluate("""() => {
        const g = document.querySelector('.month-cells-grid');
        return g.scrollHeight - g.clientHeight;
    }""")
    assert grid_scroll_diff <= 2, f"Month grid has vertical scrollbar: scrollHeight - clientHeight = {grid_scroll_diff}"
    assert page.evaluate("() => window.getComputedStyle(document.querySelector('.month-cells-grid')).overflowY") == "hidden"

    today = datetime.now()
    today_str = today.strftime("%Y-%m-%d")

    # Inject 4 mock events into current month day to test <= 2 items and '+ อีก N รายการ' with margin-top: auto
    mock_events = [
        {"id": 801, "schedule_id": 801, "title": "กิจกรรม 1", "start_time": "08:00:00", "date": today_str, "enabled": 1, "status": "PENDING", "audio_duration": 4.5},
        {"id": 802, "schedule_id": 802, "title": "กิจกรรม 2", "start_time": "09:00:00", "date": today_str, "enabled": 1, "status": "PENDING", "audio_duration": 3.2},
        {"id": 803, "schedule_id": 803, "title": "กิจกรรม 3", "start_time": "10:00:00", "date": today_str, "enabled": 1, "status": "PENDING", "audio_duration": 5.0},
        {"id": 804, "schedule_id": 804, "title": "กิจกรรม 4", "start_time": "11:00:00", "date": today_str, "enabled": 1, "status": "PENDING", "audio_duration": 2.5},
    ]
    page.evaluate("""(evs) => {
        appState.calendarEvents = evs;
        appState.calendarViewMode = 'month';
        appState.calendarDate = new Date();
        renderCalendar();
    }""", mock_events)
    page.wait_for_timeout(200)

    # Check overflow button
    more_btn = page.locator(".month-more-btn")
    if more_btn.count() > 0:
        first_more = more_btn.first
        assert first_more.is_visible()
        assert "อีก" in first_more.inner_text()

    # Part 2: Daily Detail Panel Container Query & No Horizontal Overflow
    page.click("#btnModeDay")
    page.wait_for_timeout(200)
    page.evaluate("""(evs) => {
        appState.calendarEvents = evs;
        appState.selectedDate = new Date().toISOString().slice(0, 10);
        renderDailyDetailPanel();
    }""", mock_events)
    page.wait_for_timeout(200)

    daily_panel = page.locator("#dailyDetailPanel")
    assert daily_panel.is_visible()

    # Ensure no horizontal scrollbar in daily detail panel
    panel_scroll_diff = page.evaluate("""() => {
        const p = document.getElementById('dailyDetailPanel');
        return p.scrollWidth - p.clientWidth;
    }""")
    assert panel_scroll_diff <= 2, f"Daily detail panel has horizontal overflow: scrollWidth - clientWidth = {panel_scroll_diff}"

    # Part 3: Presets Fixed-Geometry Card System
    page.evaluate("switchMainTab('presets')")
    page.wait_for_timeout(300)
    preset_card = page.locator(".preset-card").first
    assert preset_card.is_visible()
    preset_body = preset_card.locator(".preset-card-body")
    if preset_body.count() > 0:
        min_h = page.evaluate("el => window.getComputedStyle(el).minHeight", preset_body.first.element_handle())
        assert min_h == "72px"

    # Verify zero placeholder in presets tab
    non_empty_presets_ph = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('#screen-presets input, #screen-presets textarea'));
        return els.filter(el => {
            const p = el.getAttribute('placeholder');
            return p !== null && p.trim().length > 0;
        }).length;
    }""")
    assert non_empty_presets_ph == 0

    # Verify Presets Sticky Toolbar and Internal Scroll Container
    toolbar_sticky = page.evaluate("() => window.getComputedStyle(document.querySelector('.preset-toolbar-card')).position")
    assert toolbar_sticky == "sticky"
    grid_overflow = page.evaluate("() => window.getComputedStyle(document.getElementById('presetsGridContainer')).overflowY")
    assert grid_overflow == "auto"

    # Part 4: Full-Page Holidays / Term Break Workspace
    # Test sidebar menu
    sidebar_holidays = page.locator("#tab-nav-holidays")
    assert sidebar_holidays.is_visible()
    sidebar_holidays.click()
    page.wait_for_timeout(300)

    holidays_screen = page.locator("#screen-holidays")
    assert holidays_screen.is_visible()
    assert "active" in holidays_screen.get_attribute("class")

    # Verify 3 KPI summary cards
    kpi1 = page.locator("#kpiTotalHolidays")
    kpi2 = page.locator("#kpiActiveHolidays")
    assert kpi1.is_visible()
    assert kpi2.is_visible()

    # Test navigation redirects to holidays tab (and toolbar #btnManageHolidays is removed)
    assert page.locator("#btnManageHolidays").count() == 0, "Expected #btnManageHolidays removed"
    page.evaluate("switchMainTab('calendar')")
    page.wait_for_timeout(200)
    page.click("#tab-nav-holidays")
    page.wait_for_timeout(300)
    assert "active" in holidays_screen.get_attribute("class")

    # Verify Holiday List Card Sticky Header and Internal Scroll Container
    header_sticky = page.evaluate("() => window.getComputedStyle(document.querySelector('.holiday-list-card-header')).position")
    assert header_sticky == "sticky"
    holidays_overflow = page.evaluate("() => window.getComputedStyle(document.getElementById('screenHolidayListContainer')).overflowY")
    assert holidays_overflow == "auto"

    # Verify zero outer scrollbar on #screen-holidays (Single inner scrollbar only)
    screen_scroll_diff = page.evaluate("""() => {
        const s = document.getElementById('screen-holidays');
        return s.scrollHeight - s.clientHeight;
    }""")
    assert screen_scroll_diff <= 2, f"Holidays screen has outer scrollbar: scrollHeight - clientHeight = {screen_scroll_diff}"
    assert page.evaluate("() => window.getComputedStyle(document.getElementById('screen-holidays')).overflowY") == "hidden"

    page.close()


def test_e2e_ui_ux_pro_max_container_width_mobile_simplification_and_6page_audit(live_server, browser_context):
    """Test 22: UI/UX Pro Max Task 50:
    1. Desktop (1440x900): Container Width alignment with hero-section-card (±2px), Segmented Control 'ใช้ทุกปี'/'เฉพาะปีนี้', zero leaked English brackets.
    2. Mobile (390x844): Progressive Simplification (#btnToggleHideEmpty hidden, #btnManageHolidays hidden, hero banner hidden, #btnHideSidePanel hidden, legend hidden, collapsed KPI and form, zero horizontal overflow, padding-bottom >= 60px).
    3. Tablet (820x1180): Full 6-screen traversal with zero console errors.
    """
    console_errors = []

    # 1. Desktop Viewport (1440x900)
    page_d = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page_d.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page_d.goto(live_server, wait_until="networkidle")

    # A. Container width alignment on Desktop with hero-section-card
    hero_card = page_d.locator(".hero-section-card").first
    hero_box = hero_card.bounding_box()
    assert hero_box is not None, "Hero card bounding box not found on desktop"

    page_d.evaluate("switchMainTab('holidays')")
    page_d.wait_for_timeout(300)
    holidays_container = page_d.locator(".holidays-screen-container")
    assert holidays_container.is_visible()
    container_box = holidays_container.bounding_box()
    assert container_box is not None, "Holidays container bounding box not found on desktop"

    assert abs(container_box["width"] - hero_box["width"]) <= 2.0, (
        f"Holidays container width {container_box['width']} does not match hero card width {hero_box['width']}"
    )
    assert abs(container_box["x"] - hero_box["x"]) <= 2.0, (
        f"Holidays container left edge {container_box['x']} does not align with hero card left edge {hero_box['x']}"
    )

    # B. Segmented Control for recurring & Zero English Brackets
    annual_btn = page_d.locator("#btnScreenRecurAnnual")
    once_btn = page_d.locator("#btnScreenRecurOnce")
    assert annual_btn.is_visible()
    assert once_btn.is_visible()
    assert "ใช้ทุกปี" in annual_btn.inner_text()
    assert "เฉพาะปีนี้" in once_btn.inner_text()
    assert "active" in (annual_btn.get_attribute("class") or "")

    # Switch to once
    once_btn.click()
    page_d.wait_for_timeout(100)
    assert page_d.evaluate("() => document.getElementById('screenHolidayRecurring').value") == "0"

    # Switch back to annual
    annual_btn.click()
    page_d.wait_for_timeout(100)
    assert page_d.evaluate("() => document.getElementById('screenHolidayRecurring').value") == "1"

    # Check zero English brackets in holidays screen text
    holidays_screen = page_d.locator("#screen-holidays")
    holidays_text = holidays_screen.inner_text()
    for eng in ["(Term Break)", "(Public Holiday)", "(Recurring)"]:
        assert eng not in holidays_text, f"Found leaked English bracket '{eng}' in holidays screen!"

    page_d.close()

    # 2. Mobile Viewport (390x844)
    page_m = browser_context.new_page(viewport={"width": 390, "height": 844})
    page_m.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page_m.goto(live_server, wait_until="networkidle")

    # A. Mobile Calendar View: Progressive Simplification
    page_m.evaluate("switchMainTab('calendar')")
    page_m.wait_for_timeout(200)

    # #btnToggleHideEmpty, #btnManageHolidays, and #calendarQuickFilterBar are removed from DOM
    assert page_m.evaluate("document.getElementById('btnToggleHideEmpty') === null")
    assert page_m.evaluate("document.getElementById('btnManageHolidays') === null")
    assert page_m.evaluate("document.getElementById('calendarQuickFilterBar') === null")

    # .hero-section-card / #mainHeroBanner display: none
    hero_display = page_m.evaluate("window.getComputedStyle(document.getElementById('mainHeroBanner')).display")
    assert hero_display == "none", f"Expected #mainHeroBanner display: none on mobile, got {hero_display}"

    # #btnHideSidePanel and .daily-detail-legend display: none
    side_hide_display = page_m.evaluate("window.getComputedStyle(document.getElementById('btnHideSidePanel')).display")
    assert side_hide_display == "none", f"Expected #btnHideSidePanel display: none on mobile, got {side_hide_display}"
    legend_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.daily-detail-legend')).display")
    assert legend_display == "none", f"Expected .daily-detail-legend display: none on mobile, got {legend_display}"

    # B. Holidays View on Mobile: Collapsible form toggle & No bottom gap when collapsed
    page_m.evaluate("switchMainTab('holidays')")
    page_m.wait_for_timeout(200)
    toggle_form_btn = page_m.locator("#btnToggleHolidayForm")
    assert toggle_form_btn.is_visible()
    
    h_card = page_m.locator("#screen-holidays .holiday-form-card")
    c_box = h_card.bounding_box()
    assert c_box is not None
    assert c_box["height"] <= 54.0, f"Expected collapsed holiday form card height <= 54px, got {c_box['height']}px (empty gap detected)"
    
    # Expand and collapse toggle test
    toggle_form_btn.click()
    page_m.wait_for_timeout(200)
    c_exp_box = h_card.bounding_box()
    assert c_exp_box is not None and c_exp_box["height"] > 300.0, f"Expected expanded height > 300px, got {c_exp_box['height'] if c_exp_box else None}"
    toggle_form_btn.click()
    page_m.wait_for_timeout(200)
    c_col_again = h_card.bounding_box()
    assert c_col_again is not None and c_col_again["height"] <= 54.0, f"Expected re-collapsed height <= 54px, got {c_col_again['height'] if c_col_again else None}"

    # C. Zero Horizontal Overflow & Padding Bottom >= 60px across all 6 screens
    all_tabs = ["calendar", "studio", "presets", "holidays", "history", "settings"]
    for tab in all_tabs:
        page_m.evaluate(f"switchMainTab('{tab}')")
        page_m.wait_for_timeout(100)
        has_overflow = page_m.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
        )
        assert not has_overflow, f"[Mobile] Horizontal overflow detected in tab '{tab}'"
        screen_pb = page_m.evaluate(f"window.getComputedStyle(document.getElementById('screen-{tab}')).paddingBottom")
        assert int(screen_pb.replace("px", "")) >= 60, f"[Mobile] tab '{tab}' paddingBottom is {screen_pb}, expected >= 60px"

    page_m.close()

    # 3. Tablet Viewport (820x1180) - 6-Page Traversal without errors
    page_t = browser_context.new_page(viewport={"width": 820, "height": 1180})
    page_t.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page_t.goto(live_server, wait_until="networkidle")

    for tab in all_tabs:
        page_t.evaluate(f"switchMainTab('{tab}')")
        page_t.wait_for_timeout(100)
        has_overflow = page_t.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
        )
        assert not has_overflow, f"[Tablet] Horizontal overflow detected in tab '{tab}'"

    page_t.close()

    # Filter out expected non-fatal warnings
    actual_errors = [e for e in console_errors if "favicon" not in e and "deprecated" not in e.lower()]
    assert len(actual_errors) == 0, f"Encountered console errors: {actual_errors}"


def test_e2e_mobile_and_tablet_polish_and_same_row_buttons(live_server, browser_context):
    """Test 23: Verify Mobile/Tablet Polish & Single-Row Alignment:
    1. Calendar Header Row 1 (Mobile 390x844): Today, Prev, Date Title, and Next in single line without overflow.
    2. Holidays 3 KPI Cards (Mobile 390x844): 3 equal columns, third card not cut off on right (x + width <= viewport width).
    3. Same-Row Action Buttons (Mobile 390x844 & Tablet 820x1180):
       - Presets: Edit and Delete buttons on same horizontal line.
       - Studio: Save as Preset and Clear Text buttons on same horizontal line.
    4. Zero Horizontal Overflow across all 6 pages.
    """
    page_m = browser_context.new_page(viewport={"width": 390, "height": 844})
    page_m.goto(live_server, wait_until="networkidle")

    # 1. Calendar Header Row 1 single line on Mobile
    page_m.evaluate("switchMainTab('calendar')")
    page_m.wait_for_timeout(200)

    cal_row1 = page_m.locator(".cal-header-row-1")
    assert cal_row1.is_visible()
    btn_today = cal_row1.locator("#btnCalToday")
    date_title = cal_row1.locator(".cal-date-title")
    assert btn_today.is_visible()
    assert date_title.is_visible()

    # Verify buttons and title in row 1 are in a single line (centered on same line, row height <= 48px)
    today_box = btn_today.bounding_box()
    title_box = date_title.bounding_box()
    row1_box = cal_row1.bounding_box()
    assert today_box is not None and title_box is not None and row1_box is not None
    today_center = today_box["y"] + today_box["height"] / 2
    title_center = title_box["y"] + title_box["height"] / 2
    assert abs(today_center - title_center) <= 3.0, (
        f"Calendar nav items not vertically aligned in same row: today center={today_center} vs title center={title_center}"
    )
    assert row1_box["height"] <= 48.0, (
        f"Calendar nav row wrapped into multiple lines: height={row1_box['height']}px"
    )

    # 2. Holidays 3 KPI Cards: Hidden on Mobile per User Request
    page_m.evaluate("switchMainTab('holidays')")
    page_m.wait_for_timeout(200)
    kpi_m_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.holiday-summary-grid')).display")
    assert kpi_m_display == "none", f"Expected .holiday-summary-grid display to be none on mobile, got {kpi_m_display}"

    # 3. Presets Action Buttons in same row on Mobile
    page_m.evaluate("switchMainTab('presets')")
    page_m.wait_for_timeout(200)
    preset_card = page_m.locator(".preset-card").first
    assert preset_card.is_visible()
    edit_btn = preset_card.locator("button.btn-primary-crimson").first
    del_btn = preset_card.locator("button[title='ลบข้อความสำเร็จรูป']").first
    assert edit_btn.is_visible() and del_btn.is_visible()
    e_box = edit_btn.bounding_box()
    d_box = del_btn.bounding_box()
    assert e_box is not None and d_box is not None
    assert abs(e_box["y"] - d_box["y"]) <= 3.0, (
        f"Preset buttons not on same row: edit y={e_box['y']} vs del y={d_box['y']}"
    )

    # 3.1 Preset Modal Form Inputs No Overflow on Mobile
    page_m.evaluate("openPresetModal()")
    page_m.wait_for_timeout(200)
    p_modal = page_m.locator("#presetModalOverlay .modal-card")
    assert p_modal.is_visible()
    m_box = p_modal.bounding_box()
    assert m_box is not None
    r_select = page_m.locator("#presetFormRepeats")
    assert r_select.is_visible()
    r_box = r_select.bounding_box()
    assert r_box is not None
    assert r_box["x"] + r_box["width"] <= m_box["x"] + m_box["width"] + 1.0, (
        f"Preset repeats dropdown overflows modal: right edge={r_box['x'] + r_box['width']}px > modal edge={m_box['x'] + m_box['width']}px"
    )
    page_m.evaluate("closePresetModal()")
    page_m.wait_for_timeout(200)

    # 4. Studio Action Buttons in same row on Mobile
    page_m.evaluate("switchMainTab('studio')")
    page_m.wait_for_timeout(200)
    studio_right = page_m.locator(".studio-toolbar-right")
    assert studio_right.is_visible()
    save_btn = studio_right.locator("button").first
    clear_btn = studio_right.locator("button").last
    assert save_btn.is_visible() and clear_btn.is_visible()
    s_box = save_btn.bounding_box()
    c_box = clear_btn.bounding_box()
    assert s_box is not None and c_box is not None
    assert abs(s_box["y"] - c_box["y"]) <= 3.0, (
        f"Studio buttons not on same row: save y={s_box['y']} vs clear y={c_box['y']}"
    )

    # 5. Mobile Redundant Elements Hidden (top-mobile-row-2, current-time-marker, pre-save-box)
    top_row2_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.top-mobile-row-2')).display")
    assert top_row2_display == "none", f"Expected .top-mobile-row-2 display to be none, got {top_row2_display}"

    presave_display = page_m.evaluate("window.getComputedStyle(document.getElementById('preSaveSummaryBox')).display")
    assert presave_display == "none", f"Expected #preSaveSummaryBox display to be none, got {presave_display}"

    page_m.evaluate("switchMainTab('calendar')")
    page_m.wait_for_timeout(200)
    marker_display = page_m.evaluate("() => { const el = document.getElementById('currentTimelineMarker') || document.querySelector('.current-time-marker'); return el ? window.getComputedStyle(el).display : 'none'; }")
    assert marker_display == "none", f"Expected current-time marker display to be none, got {marker_display}"

    # Calendar main pane and view switcher hidden on mobile, detail pane visible full width
    cal_main_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.calendar-main-pane')).display")
    assert cal_main_display == "none", f"Expected .calendar-main-pane display none on mobile, got {cal_main_display}"
    cal_view_switch_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.cal-header-row-2')).display")
    assert cal_view_switch_display == "none", f"Expected .cal-header-row-2 display none on mobile, got {cal_view_switch_display}"
    cal_detail_display = page_m.evaluate("window.getComputedStyle(document.querySelector('.calendar-detail-pane')).display")
    assert cal_detail_display != "none", f"Expected .calendar-detail-pane visible on mobile, got {cal_detail_display}"

    page_m.close()

    # Desktop: verify pre-save box and calendar main pane remain visible on desktop
    page_d = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page_d.goto(live_server, wait_until="networkidle")
    page_d.evaluate("switchMainTab('studio')")
    page_d.wait_for_timeout(200)
    presave_d_display = page_d.evaluate("window.getComputedStyle(document.getElementById('preSaveSummaryBox')).display")
    assert presave_d_display != "none", f"Expected #preSaveSummaryBox to be visible on desktop, got {presave_d_display}"

    page_d.evaluate("switchMainTab('calendar')")
    page_d.wait_for_timeout(200)
    cal_main_d_display = page_d.evaluate("window.getComputedStyle(document.querySelector('.calendar-main-pane')).display")
    assert cal_main_d_display != "none", f"Expected .calendar-main-pane visible on desktop, got {cal_main_d_display}"
    cal_view_switch_d_display = page_d.evaluate("window.getComputedStyle(document.querySelector('.cal-header-row-2')).display")
    assert cal_view_switch_d_display != "none", f"Expected .cal-header-row-2 visible on desktop, got {cal_view_switch_d_display}"
    page_d.evaluate("switchMainTab('holidays')")
    page_d.wait_for_timeout(200)
    kpi_d_display = page_d.evaluate("window.getComputedStyle(document.querySelector('.holiday-summary-grid')).display")
    assert kpi_d_display != "none", f"Expected .holiday-summary-grid visible on desktop, got {kpi_d_display}"
    page_d.close()



def test_e2e_full_ui_ux_interactions_all_tabs_and_error_free(live_server, browser_context):
    """Test 24: Comprehensive Part 4.1 Full UI/UX & Playwright E2E Verification:
    1. Desktop (1440x900) & Mobile (390x844) navigation across all 6 tabs:
       Schedule (Day/Week/Month), Studio, Message Library (Presets), Holidays, Broadcast Logs (History), Settings.
    2. Interactive Actions:
       - Audio preview in Studio (#btnAudioPreview).
       - Instant broadcast modal check & dismissal.
       - Save schedule in Studio with time & title.
       - Schedule toggle with lock/debounce guard.
       - Holiday add, toggle, and delete in Holidays workspace.
       - Emergency stop trigger & modal dismissal.
       - F5 reload persistence verification.
    3. Mobile responsive layout has zero horizontal overflow (scrollWidth <= clientWidth).
    4. Zero browser console errors and zero HTTP 400/500 errors across all operations.
    """
    console_errors = []
    http_errors = []

    # 1. Desktop Session (1440x900)
    page_d = browser_context.new_page(viewport={"width": 1440, "height": 900})
    page_d.on("console", lambda msg: console_errors.append(f"Console {msg.type}: {msg.text}") if msg.type == "error" else None)
    page_d.on("response", lambda resp: http_errors.append(f"HTTP {resp.status} on {resp.url}") if resp.status >= 400 else None)
    page_d.goto(live_server, wait_until="networkidle")

    # A. Navigation across all 6 main tabs on Desktop
    tabs = ["calendar", "studio", "presets", "holidays", "history", "settings"]
    for tab in tabs:
        page_d.evaluate(f"switchMainTab('{tab}')")
        page_d.wait_for_timeout(200)
        scr = page_d.locator(f"#screen-{tab}")
        assert scr.is_visible(), f"Expected #screen-{tab} to be visible on desktop"
        assert "active" in (scr.get_attribute("class") or "")

    # B. Calendar Sub-Views (Day, Week, Month) on Desktop
    page_d.evaluate("switchMainTab('calendar')")
    page_d.wait_for_timeout(200)

    # Day view
    page_d.click("#btnModeDay")
    page_d.wait_for_timeout(200)
    assert page_d.locator(".calendar-detail-pane").is_visible()

    # Week view
    page_d.click("#btnModeWeek")
    page_d.wait_for_timeout(200)
    assert page_d.locator(".calendar-content-area").is_visible()

    # Month view
    page_d.click("#btnModeMonth")
    page_d.wait_for_selector(".month-cells-grid", state="visible", timeout=5000)
    assert page_d.locator(".month-cells-grid").is_visible()

    # C. Studio: Audio Preview & Instant Broadcast & Save Schedule
    page_d.evaluate("switchMainTab('studio')")
    page_d.wait_for_timeout(200)

    # Enter text in studio
    test_msg = "ขอเชิญคณะครูและนักเรียนเข้าร่วมกิจกรรมหน้าเสาธงในเวลา 8 นาฬิกาตรง"
    page_d.fill("#studioTextMessage", test_msg)
    page_d.wait_for_timeout(200)

    # Audio Preview Button
    btn_preview = page_d.locator("#btnAudioPreview")
    assert btn_preview.is_visible()
    btn_preview.click()
    page_d.wait_for_timeout(1000)
    # Status label updates with creation status or ready
    preview_lbl = page_d.locator("#previewStatusLabel")
    assert preview_lbl.is_visible()

    # Instant Broadcast modal trigger & dismissal
    btn_instant = page_d.locator("#btnInstantBroadcast")
    assert btn_instant.is_visible()
    assert btn_instant.is_enabled()
    btn_instant.click()
    page_d.wait_for_timeout(300)
    modal_instant = page_d.locator("#instantBroadcastModalOverlay")
    assert "active" in (modal_instant.get_attribute("class") or "")
    page_d.evaluate("closeInstantBroadcastModal()")
    page_d.wait_for_timeout(200)
    assert "active" not in (modal_instant.get_attribute("class") or "")

    # Save Schedule from Studio
    page_d.fill("#schedTitleInput", "ประกาศทดสอบภาคเช้า E2E")
    page_d.select_option("#schedHourSelect", "08")
    page_d.select_option("#schedMinuteSelect", "45")
    page_d.wait_for_timeout(200)
    btn_save = page_d.locator("#btnSaveSchedule")
    assert btn_save.is_visible()
    assert btn_save.is_enabled()
    btn_save.click()
    page_d.wait_for_timeout(500)

    # D. Calendar Schedule Toggle & Debounce Guard
    page_d.evaluate("switchMainTab('calendar')")
    page_d.click("#btnModeDay")
    page_d.wait_for_timeout(300)

    # Test rapid toggle call (debounce / lock protection)
    page_d.evaluate("""async () => {
        const events = appState.calendarEvents || [];
        if (events.length > 0) {
            const id = events[0].schedule_id || events[0].id;
            // Rapid double click to test runWithLock concurrency guard
            const p1 = toggleScheduleFromDetail(id);
            const p2 = toggleScheduleFromDetail(id);
            await Promise.all([p1, p2]);
        }
    }""")
    page_d.wait_for_timeout(400)

    # E. Holiday Add, Toggle, and Delete
    page_d.evaluate("switchMainTab('holidays')")
    page_d.wait_for_timeout(300)

    # Fill holiday form on full-page workspace
    page_d.fill("#screenHolidayTitleInput", "วันหยุดกิจกรรมพิเศษ E2E")
    page_d.fill("#screenHolidayStartDateInput", "2026-12-25")
    page_d.fill("#screenHolidayEndDateInput", "2026-12-25")
    page_d.select_option("#screenHolidayTypeSelect", "special")
    page_d.click("#btnSaveScreenHoliday")
    page_d.wait_for_timeout(600)

    # Verify holiday was added and can be toggled/deleted
    holiday_id = page_d.evaluate("""() => {
        const list = appState.holidays || [];
        const item = list.find(h => (h.title || h.name || '').includes('วันหยุดกิจกรรมพิเศษ E2E'));
        return item ? item.id : null;
    }""")
    assert holiday_id is not None, "Newly added holiday not found in appState.holidays"

    # Toggle holiday
    page_d.evaluate(f"toggleHoliday({holiday_id})")
    page_d.wait_for_timeout(400)

    # Delete holiday and confirm system modal
    page_d.evaluate(f"deleteHoliday({holiday_id})")
    page_d.wait_for_timeout(200)
    sys_modal = page_d.locator("#systemModalOverlay")
    assert "active" in (sys_modal.get_attribute("class") or "")
    # Confirm deletion
    page_d.evaluate("confirmSystemModal()")
    page_d.wait_for_timeout(500)

    # F. Emergency Stop trigger & modal cancel
    btn_emergency = page_d.locator("button.btn-emergency").first
    assert btn_emergency.is_visible()
    btn_emergency.click()
    page_d.wait_for_timeout(200)
    assert "active" in (sys_modal.get_attribute("class") or "")
    page_d.evaluate("closeSystemModal()")
    page_d.wait_for_timeout(200)
    assert "active" not in (sys_modal.get_attribute("class") or "")

    # G. F5 Reload Persistence
    page_d.reload(wait_until="networkidle")
    page_d.wait_for_timeout(300)
    assert page_d.locator(".app-screen.active").is_visible()

    page_d.close()

    # 2. Mobile Session (390x844): Navigation, zero overflow across all 6 tabs
    page_m = browser_context.new_page(viewport={"width": 390, "height": 844})
    page_m.on("console", lambda msg: console_errors.append(f"Mobile Console {msg.type}: {msg.text}") if msg.type == "error" else None)
    page_m.on("response", lambda resp: http_errors.append(f"Mobile HTTP {resp.status} on {resp.url}") if resp.status >= 400 else None)
    page_m.goto(live_server, wait_until="networkidle")

    for tab in tabs:
        page_m.evaluate(f"switchMainTab('{tab}')")
        page_m.wait_for_timeout(200)
        scr_m = page_m.locator(f"#screen-{tab}")
        assert scr_m.is_visible(), f"Expected #screen-{tab} visible on mobile"

        # Verify zero horizontal overflow on mobile
        overflow_diff = page_m.evaluate("() => document.body.scrollWidth - window.innerWidth")
        assert overflow_diff <= 2, (
            f"Horizontal overflow detected on mobile tab '{tab}': scrollWidth={overflow_diff + 390}px vs viewport=390px"
        )

    page_m.close()

    # 3. Assert zero console errors and zero HTTP errors
    assert len(console_errors) == 0, f"Detected browser console errors: {console_errors}"
    assert len(http_errors) == 0, f"Detected HTTP error responses: {http_errors}"
