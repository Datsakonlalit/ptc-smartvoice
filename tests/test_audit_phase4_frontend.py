"""Phase 4 TDD regression tests: Frontend SPA Security, Bug Fixes, and Performance."""

from __future__ import annotations

from pathlib import Path
import re
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _read_index() -> str:
    return (ROOT_DIR / "tests" / "_built" / "index.html").read_text(encoding="utf-8")


def test_frontend_xss_hardening_in_history_toast_modal_nodes_presets_storage() -> None:
    html = _read_index()

    # History table must escape msgText before injecting into tr.innerHTML
    assert "const safeMsgText = escapeHtml(msgText);" in html
    assert ">${msgText}</td>" not in html

    # showToast must not interpolate raw ${message} into innerHTML
    assert '<span style="flex:1;">${message}</span>' not in html

    # showSystemModal must escape message before .replace(/\n/g, "<br>")
    assert 'String(message).replace(/\\n/g, "<br>")' not in html

    # renderV3ChildNodes encodedId must escape single quotes too (encodeURIComponent leaves ' raw!)
    assert "encodeURIComponent(n.node_id).replace(/'/g" in html

    # renderPresetsList must not pass raw '${escapeHtml(p.title)}' into JS single-quoted onclick
    assert "testPresetOnPA(${p.id}, '${escapeHtml(p.title)}')" not in html
    assert "confirmDeletePreset(${p.id}, '${escapeHtml(p.title)}')" not in html

    # loadBoardStorageManager must URL-encode file_key (including ') for inline JS handlers
    assert "toggleBoardStorageLock('${safeKey}'" not in html
    assert "deleteBoardStorageFile('${safeKey}'" not in html


def test_frontend_bugfixes_allschedules_audio_instant_upload_tab_ws_fallback_and_zeros() -> None:
    html = _read_index()

    # 1. loadAllInitialData must set appState.allSchedules (not wrong appState.schedules)
    assert "appState.schedules = initData.schedules;" not in html
    assert "appState.allSchedules = initData.schedules;" in html

    # 2. loadCalendarEvents must run fetches in parallel with Promise.all
    m_cal = re.search(r"async function loadCalendarEvents[\s\S]{0,4500}?renderCalendar\(\);", html)
    assert m_cal is not None
    assert "Promise.all(" in m_cal.group(0), "loadCalendarEvents should parallelize fetches with Promise.all"

    # 3. Studio audio-file mode must be allowed in instant broadcast modal & trigger
    assert "if (!text && !studioState.isAudioFileMode)" in html

    # 4. uploadCustomAudioPreset must NOT disable btn before runWithLock (causes stuck disabled btn)
    m_up = re.search(r"async function uploadCustomAudioPreset[\s\S]{0,1200}?runWithLock\(", html)
    assert m_up is not None
    assert "btn.disabled = true" not in m_up.group(0)

    # 5. Missing function names fixed
    assert "typeof loadInitialData === \"function\"" not in html
    assert "typeof loadCalendarData === \"function\"" not in html
    assert "typeof fetchSystemStatus === \"function\"" not in html

    # 6. prewarm_seconds === 0 & cooldown_seconds === 0 must not be ignored as falsy
    assert "if (pw && s.prewarm_seconds)" not in html
    assert "if (cd && s.cooldown_seconds)" not in html

    # 7. syncWorldTimeToSystem must sync master server clock offset properly
    assert "appState.serverTimeOffsetMs = parsed.getTime()" not in html

    # 8. triggerEmergencyStop must also stop detached preset browser audio
    m_es = re.search(r"async function triggerEmergencyStop[\s\S]{0,1600}?/api/emergency-stop", html)
    assert m_es is not None
    assert "_stopAllPresetBrowserAudio" in m_es.group(0)

    # 9. initRealtimeFeed must fall back to pollStatusFallback on repeated WS closes (offline)
    m_ws = re.search(r"function initRealtimeFeed[\s\S]{0,3500}?function pollStatusFallback", html)
    assert m_ws is not None
    assert "pollStatusFallback" in m_ws.group(0) and "wsCloseCount" in m_ws.group(0)

    # 10. deleteV3ChildNode must confirm before deleting
    m_del = re.search(r"async function deleteV3ChildNode[\s\S]{0,700}?DELETE", html)
    assert m_del is not None
    assert "showPtcConfirmModal" in m_del.group(0)
