import pytest
from playwright.sync_api import sync_playwright

def test_browser_preset_edit_and_studio_sync():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.goto("http://127.0.0.1:8000")
        page.wait_for_selector("#nav-tab-presets", timeout=8000)

        # 1. Switch to Presets tab
        page.click("#nav-tab-presets")
        page.wait_for_selector(".preset-row-item", timeout=5000)
        
        # Verify 5 buttons exist in first preset
        first_row = page.locator(".preset-row-item").first
        assert first_row.locator(".btn-preset-preview").count() == 1
        assert first_row.locator(".btn-preset-test-pa").count() == 1
        assert first_row.locator(".btn-preset-edit").count() == 1
        assert first_row.locator(".btn-preset-apply").count() == 1
        assert first_row.locator(".btn-preset-delete").count() == 1
        
        # 2. Click Edit button
        first_row.locator(".btn-preset-edit").click()
        page.wait_for_selector("#presetModalOverlay.active", timeout=3000)
        
        # Check modal title and input
        assert page.locator("#presetModalTitleText").is_visible()
        title_val = page.locator("#presetFormTitle").input_value()
        assert len(title_val) > 0
        
        # Close modal
        page.click("#presetModalOverlay .btn-secondary:has-text('✕')")
        page.wait_for_selector("#presetModalOverlay", state="hidden", timeout=3000)
        
        # 3. Check Studio Chips and filter behavior
        page.click("#nav-tab-studio")
        page.wait_for_selector("#studioPresetChipsContainer", timeout=5000)
        chips_text = page.locator("#studioPresetChipsContainer").text_content()
        assert "ข้อความ/เสียงสำเร็จรูป:" in chips_text
        
        # 4. Test Responsive layout on Desktop, Tablet, and Mobile
        page.click("#nav-tab-presets")
        page.wait_for_selector(".preset-row-item", timeout=5000)
        for w, h in [(1920, 1080), (768, 1024), (375, 812)]:
            page.set_viewport_size({"width": w, "height": h})
            page.wait_for_timeout(300)
            body_overflow = page.evaluate("() => document.body.scrollWidth <= window.innerWidth + 2")
            assert body_overflow, f"Horizontal overflow detected at width {w}px"
            
        browser.close()
