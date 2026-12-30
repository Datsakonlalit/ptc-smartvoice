import os
import re

def test_frontend_image_optimization():
    for p in ["tests/_built/index.html", "deploy_phase2/static/index.html"]:
        with open(p, "r", encoding="utf-8") as f:
            html = f.read()

        # Logo uses local webp with explicit dimensions
        assert "/static/ptc_logo.webp" in html, f"{p} must use /static/ptc_logo.webp"
        assert 'width="51" height="34"' in html or "width='51' height='34'" in html, f"{p} must define width 51 height 34 for logo"
        assert "image.makewebcdn.com" not in html, f"{p} must not contain external makewebcdn URL"

        # Hero banner uses webp
        assert "/static/hero_banner.webp" in html, f"{p} must use /static/hero_banner.webp"


def test_frontend_seo_and_dom_optimization():
    for p in ["tests/_built/index.html", "deploy_phase2/static/index.html"]:
        with open(p, "r", encoding="utf-8") as f:
            html = f.read()

        # Meta description
        assert '<meta name="description" content="ระบบเสียงตามสายอัจฉริยะ PTC SmartVoice">' in html, f"{p} must have meta description"

        # Initial title text in daily-detail-title-text
        assert 'class="daily-detail-title-text"' in html, f"{p} must have static daily-detail-title-text"

        # schedMinuteSelect should not have 60 static options
        min_select_match = re.search(r'<select[^>]*id="schedMinuteSelect"[^>]*>(.*?)</select>', html, re.DOTALL)
        assert min_select_match, f"{p} must have schedMinuteSelect"
        options_count = min_select_match.group(1).count("<option")
        assert options_count <= 2, f"{p} schedMinuteSelect should be dynamically populated, got {options_count} static options"

        # Uses /api/init in loadAllInitialData
        assert "/api/init" in html, f"{p} must call /api/init"
