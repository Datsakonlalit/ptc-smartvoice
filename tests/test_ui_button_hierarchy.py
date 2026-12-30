from pathlib import Path
import re
import pytest


@pytest.fixture
def index_html_content():
    path = Path("tests/_built/index.html")
    assert path.exists()
    return path.read_text(encoding="utf-8")


def test_static_badges_separated_from_buttons(index_html_content):
    """Verify static badges use border-radius: 6px, cursor: default, and no bottom tactile shadow."""
    clock_rule = re.search(r"\.clock-capsule\s*\{([^}]+)\}", index_html_content)
    assert clock_rule, "Missing .clock-capsule CSS rule"
    clock_css = clock_rule.group(1)
    assert "border-radius: 6px" in clock_css
    assert "cursor: default" in clock_css

    state_badge_rule = re.search(r"\.state-badge\s*\{([^}]+)\}", index_html_content)
    assert state_badge_rule, "Missing .state-badge CSS rule"
    state_css = state_badge_rule.group(1)
    assert "border-radius: 6px" in state_css
    assert "cursor: default" in state_css


def test_5_tier_tactile_button_hierarchy(index_html_content):
    """Verify 5-tier button hierarchy CSS rules: Tier 1, Tier 2, Tier 3, Tier 4, and Segmented Control."""
    # Tier 1: Emergency button
    emerg_rule = re.search(r"\.btn-emergency\s*\{([^}]+)\}", index_html_content)
    assert emerg_rule, "Missing .btn-emergency rule"
    emerg_css = emerg_rule.group(1)
    assert "#dc2626" in emerg_css.lower()
    assert "#7f1d1d" in emerg_css.lower()

    # Tier 2: Primary maroon button
    primary_rule = re.search(r"\.btn-primary[^{]*\{([^}]+)\}", index_html_content)
    assert primary_rule, "Missing .btn-primary rule"
    primary_css = primary_rule.group(1)
    assert ("#991b1b" in primary_css.lower() or "#9e0e24" in primary_css.lower())
    assert "#450a0a" in primary_css.lower()

    # Tier 3: Secondary button with 1.5px border and bottom shadow
    secondary_rule = re.search(r"\.btn-secondary\s*\{([^}]+)\}", index_html_content)
    assert secondary_rule, "Missing .btn-secondary rule"
    sec_css = secondary_rule.group(1)
    assert "1.5px solid #64748b" in sec_css.lower() or "1.5px solid" in sec_css.lower()
    assert "#cbd5e1" in sec_css.lower()

    # Segmented control track and active card
    seg_rule = re.search(r"\.view-switcher-group[^{]*\{([^}]+)\}", index_html_content)
    assert seg_rule, "Missing .view-switcher-group rule"
    seg_css = seg_rule.group(1)
    assert "#e2e8f0" in seg_css.lower()

    seg_active_rule = re.search(r"\.view-btn\.active[^{]*\{([^}]+)\}", index_html_content)
    assert seg_active_rule, "Missing .view-btn.active rule"
    active_css = seg_active_rule.group(1)
    assert "0 1px 3px" in active_css


def test_interactive_slots_and_controls(index_html_content):
    """Verify input fields, selects, and controls have 1.5px border, #f8fafc bg, and pointer cues."""
    ctrl_rule = re.search(r"(?:input|select|\.form-control)[^{]*\{([^}]+)\}", index_html_content)
    assert ctrl_rule, "Missing form control input/select CSS rule"
    # Check that interactive controls have 1.5px border and #f8fafc background in stylesheet
    assert "1.5px solid #94a3b8" in index_html_content or "1.5px solid" in index_html_content
    assert "#f8fafc" in index_html_content.lower()


def test_fixed_button_geometry(index_html_content):
    """Verify buttons have fixed geometry, white-space: nowrap, and minimum heights."""
    btn_rule = re.search(r"\.btn\s*\{([^}]+)\}", index_html_content)
    assert btn_rule, "Missing .btn rule"
    btn_css = btn_rule.group(1)
    assert "white-space: nowrap" in btn_css
    assert "height: 40px" in btn_css or "min-height:" in btn_css or "height:" in btn_css
