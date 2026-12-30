"""PTC Voice: a board saved as 'IP:8000' by an older version must still be shown and switched to."""

import json
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "desktop-rust" / "dist" / "index.html"
TAURI = """window.__TAURI__ = {core: {invoke: async (c) => c === 'scan_lan_boards' ? [] : {ok: false}},
  event: {listen: async () => () => {}}, window: {getCurrentWindow: () => ({})}};"""


def test_old_profile_is_repaired_and_the_mark_follows_the_board_in_use():
    api = pytest.importorskip("playwright.sync_api")
    saved = [
        {"id": "a", "alias": "PIC_IOT", "host": "192.168.102.98:8000", "username": "root"},
        {"id": "b", "alias": "again", "host": "192.168.102.98", "username": "root"},
        {"id": "c", "alias": "HOME", "host": "192.168.1.142", "username": "root"},
    ]
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.add_init_script(TAURI)
        page.goto(PAGE.as_uri())
        key = page.evaluate("STORAGE_KEY_PROFILES")
        page.evaluate("([k, v]) => { localStorage.setItem(k, v); loadMasterProfiles(); switchTab('master-manage'); }", [key, json.dumps(saved)])
        stored = json.loads(page.evaluate("k => localStorage.getItem(k)", key))
        assert [p["host"] for p in stored] == ["192.168.102.98", "192.168.1.142"]
        cards = page.locator("#masterProfilesGrid .profile-card")
        page.evaluate("applyMasterHost('192.168.1.142', false)")
        assert "กำลังคุม" in cards.nth(1).inner_text() and "สำรอง" in cards.nth(0).inner_text()
        cards.nth(0).get_by_role("button", name="สลับมาคุมบอร์ดนี้").click()
        assert "กำลังคุม" in cards.nth(0).inner_text() and "สำรอง" in cards.nth(1).inner_text()
        assert page.evaluate("getConn().host") == "192.168.102.98"
        browser.close()


def test_memory_is_shown_without_pressing_anything():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.add_init_script(TAURI)
        page.goto(PAGE.as_uri())
        text = lambda name: page.locator(f"#{name}").inner_text()  # noqa: E731
        page.evaluate("showMemoryFromHealth({status: 'ok'})")
        assert text("ovRam") == "-" and "ตรวจสถานะตอนนี้" in text("ovRamSub")
        page.evaluate("showMemoryFromHealth({memory: {available_mb: 348, total_mb: 495, swap_free_mb: 200, swap_total_mb: 247}})")
        assert (text("ovRam"), text("ovZram")) == ("348 MB", "200 MB") and "495 MB" in text("ovRamSub")
        page.evaluate("showMemoryFromHealth({status: 'ok'})")
        assert text("ovRam") == "348 MB"
        page.evaluate("showMemory('351', 0, '?')")
        assert text("ovRam") == "351 MB" and text("ovZram") == "-"
        page.evaluate("showMemoryFromHealth({memory: {available_mb: 9, total_mb: 495, swap_free_mb: 0, swap_total_mb: 0}})")
        assert text("ovZram") == "ไม่มี"
        browser.close()


def test_pi_reports_its_memory(tmp_path):
    from app.hardware.hardware_monitor import read_memory

    source = tmp_path / "meminfo"
    source.write_text("MemTotal:  507400 kB\nMemFree: 1 kB\nMemAvailable: 356800 kB\nSwapTotal: 253952 kB\nSwapFree: 204800 kB\nHugePages_Total: 0\n")
    assert read_memory(source) == {"available_mb": 348, "total_mb": 495, "swap_free_mb": 200, "swap_total_mb": 248}
    assert read_memory(tmp_path / "missing") is None
