from pathlib import Path
import re


def test_settings_layout_reorganized():
    """Verify reorganized layout in static/index.html after removing Master Pause:
    Top 3 Symmetrical Cards:
      1. settingsRelayCard (ควบคุมไฟเพาเวอร์แอมป์ลำโพงด้วยมือ)
      2. settingsTimeSyncCard (ตั้งค่าและซิงค์เวลามาตรฐาน)
      3. settingsSystemStatusCard (สถานะความพร้อมของระบบ)
    Full-Width Middle:
      4. hwDiagnosticsCard (ศูนย์ตรวจวัดและทดสอบฮาร์ดแวร์ - 4 กล่องแนวนอน + 3 ปุ่ม)
    Full-Width Bottom:
      5. settingsFactoryResetCard (ล้างข้อมูลทั้งระบบ)
    No settingsMasterPauseCard.
    """
    html_text = Path("tests/_built/index.html").read_text(encoding="utf-8")

    container_match = re.search(r'<div class="settings-container">(.*?)<!--\s*MODAL', html_text, re.DOTALL)
    assert container_match, "Could not find settings-container"
    container_html = container_match.group(1)

    # settingsMasterPauseCard restored per user request #6
    assert 'id="settingsMasterPauseCard"' in container_html

    # Top 3 Symmetrical Cards:
    # 1. settingsRelayCard
    assert 'id="settingsRelayCard"' in container_html
    assert 'id="settingsRelayBadge"' in container_html
    assert "ควบคุมไฟเพาเวอร์แอมป์ลำโพงด้วยมือ" in container_html

    # 2. settingsTimeSyncCard
    assert 'id="settingsTimeSyncCard"' in container_html
    assert 'id="settingsBoardTime"' in container_html
    assert 'id="settingsBrowserTime"' in container_html
    assert "ตั้งค่าและซิงค์เวลามาตรฐาน" in container_html

    # 3. settingsSystemStatusCard
    assert 'id="settingsSystemStatusCard"' in container_html
    assert 'id="settingsNetworkBadge"' in container_html
    assert "สถานะความพร้อมของระบบ" in container_html

    # Full-Width Middle Card: hwDiagnosticsCard with grid-column: 1 / -1
    assert 'id="hwDiagnosticsCard"' in container_html
    assert 'id="btnTestRelay"' in container_html
    assert 'id="btnTestSpeaker"' in container_html
    assert 'id="btnSelfCheck"' in container_html

    hw_card_match = re.search(r'<div class="settings-card"[^>]*id="hwDiagnosticsCard"[^>]*>', container_html)
    assert hw_card_match, "hwDiagnosticsCard not found"
    assert "grid-column: 1 / -1" in hw_card_match.group(0), "hwDiagnosticsCard must span full-width (grid-column: 1 / -1)"

    # Full-Width Bottom Card: settingsFactoryResetCard with grid-column: 1 / -1
    assert 'id="settingsFactoryResetCard"' in container_html
    reset_card_match = re.search(r'<div class="settings-card[^"]*"[^>]*id="settingsFactoryResetCard"[^>]*>', container_html)
    assert reset_card_match, "settingsFactoryResetCard not found"
    assert "grid-column: 1 / -1" in reset_card_match.group(0), "settingsFactoryResetCard must span full-width (grid-column: 1 / -1)"
