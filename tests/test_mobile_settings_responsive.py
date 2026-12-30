import os
import pytest
from playwright.sync_api import sync_playwright

def test_mobile_settings_cards_full_width_and_no_text_overflow():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        file_path = "file:///" + os.path.abspath("tests/_built/index.html").replace("\\", "/")
        page.goto(file_path)
        
        # Switch to settings tab
        page.evaluate("switchMainTab('settings')")
        
        # Evaluate layout dimensions
        result = page.evaluate('''() => {
            const container = document.querySelector('.settings-container');
            const containerRect = container.getBoundingClientRect();
            
            const cardIds = [
                'settingsRelayCard',
                'settingsTimeSyncCard',
                'settingsSystemStatusCard',
                'hwDiagnosticsCard',
                'settingsFactoryResetCard'
            ];
            
            const cards = cardIds.map(id => {
                const el = document.getElementById(id);
                const rect = el.getBoundingClientRect();
                return {
                    id: id,
                    width: rect.width,
                    containerWidth: containerRect.width,
                    isFullWidth: Math.abs(rect.width - containerRect.width) < 2
                };
            });
            
            const btnSpeaker = document.getElementById('btnTestSpeaker');
            const btnRelay = document.getElementById('btnTestRelay');
            
            const btnSpeakerOverflow = btnSpeaker ? (btnSpeaker.scrollWidth > btnSpeaker.offsetWidth) : false;
            const btnRelayOverflow = btnRelay ? (btnRelay.scrollWidth > btnRelay.offsetWidth) : false;
            
            const hwCard = document.getElementById('hwDiagnosticsCard');
            const hwCardRect = hwCard.getBoundingClientRect();
            const btnSpeakerRect = btnSpeaker ? btnSpeaker.getBoundingClientRect() : null;
            const btnSpeakerWithinCard = btnSpeakerRect ? (btnSpeakerRect.right <= hwCardRect.right + 2) : false;
            
            return {
                containerWidth: containerRect.width,
                cards: cards,
                btnSpeakerOverflow: btnSpeakerOverflow,
                btnRelayOverflow: btnRelayOverflow,
                btnSpeakerWithinCard: btnSpeakerWithinCard,
                speakerScrollWidth: btnSpeaker ? btnSpeaker.scrollWidth : 0,
                speakerOffsetWidth: btnSpeaker ? btnSpeaker.offsetWidth : 0
            };
        }''')
        
        browser.close()
        
        # Assertions
        for card in result["cards"]:
            assert card["isFullWidth"], (
                f"Card {card['id']} does not fill container width! "
                f"Card width: {card['width']}, Container width: {card['containerWidth']}"
            )
            
        assert not result["btnSpeakerOverflow"], (
            f"btnTestSpeaker text overflows button! "
            f"scrollWidth={result['speakerScrollWidth']} > offsetWidth={result['speakerOffsetWidth']}"
        )
        assert not result["btnRelayOverflow"], "btnTestRelay text overflows button!"
        assert result["btnSpeakerWithinCard"], "btnTestSpeaker sticks out of hwDiagnosticsCard!"
