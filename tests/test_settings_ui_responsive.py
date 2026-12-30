import os
import re
import pytest

def test_settings_ui_cards_stretch_full_width_and_no_overflow():
    html_path = os.path.join(os.path.dirname(__file__), "..", "tests", "_built", "index.html")
    assert os.path.exists(html_path), "static/index.html must exist"
    
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()

    # 1. Verify buttons do not have hardcoded min-width:140px that overflows text
    assert 'id="btnTestSpeaker"' in html
    speaker_btn_match = re.search(r'<button[^>]*id="btnTestSpeaker"[^>]*>', html)
    assert speaker_btn_match, "btnTestSpeaker must exist in HTML"
    assert "min-width:140px" not in speaker_btn_match.group(0), "btnTestSpeaker must not have hardcoded min-width:140px"
    assert "min-width: 140px" not in speaker_btn_match.group(0), "btnTestSpeaker must not have hardcoded min-width: 140px"

    relay_btn_match = re.search(r'<button[^>]*id="btnTestRelay"[^>]*>', html)
    assert relay_btn_match, "btnTestRelay must exist in HTML"
    assert "min-width:140px" not in relay_btn_match.group(0), "btnTestRelay must not have hardcoded min-width:140px"
    assert "min-width: 140px" not in relay_btn_match.group(0), "btnTestRelay must not have hardcoded min-width: 140px"

    self_check_match = re.search(r'<button[^>]*id="btnSelfCheck"[^>]*>', html)
    assert self_check_match, "btnSelfCheck must exist in HTML"
    assert "min-width:140px" not in self_check_match.group(0), "btnSelfCheck must not have hardcoded min-width:140px"
    assert "min-width: 140px" not in self_check_match.group(0), "btnSelfCheck must not have hardcoded min-width: 140px"

    # 2. Verify settingsRelayCard card-title does not have white-space:nowrap causing horizontal overflow
    relay_card_start = html.find('id="settingsRelayCard"')
    assert relay_card_start != -1
    relay_card_snippet = html[relay_card_start:relay_card_start + 400]
    assert 'style="white-space:nowrap;"' not in relay_card_snippet, "Relay card title must not have white-space:nowrap causing overflow"

    # 3. Verify settings-card stretches to 100% width on small screens
    assert '.settings-card' in html
    # Check that settings-card has align-self: stretch or width: 100%
    card_rules = re.findall(r'\.settings-card\s*\{[^}]+\}', html)
    has_card_full_width = any("width: 100%" in r or "width:100%" in r for r in card_rules)
    assert has_card_full_width, ".settings-card must have width: 100% in base styles"

    # 4. Verify settings-container does not shrink-to-fit with align-items: start in base styles
    container_base_match = re.search(r'\.settings-container\s*\{([^}]+)\}', html)
    assert container_base_match, ".settings-container rule must exist"
    assert "align-items: start" not in container_base_match.group(1), ".settings-container must not have align-items: start"

    # 5. Verify factory-reset-meta does not have rigid min-width:280px causing card pushout
    reset_card_start = html.find('id="settingsFactoryResetCard"')
    assert reset_card_start != -1
    reset_card_snippet = html[reset_card_start:reset_card_start + 500]
    assert "min-width:280px" not in reset_card_snippet and "min-width: 280px" not in reset_card_snippet, "Factory reset meta must not have min-width:280px"
