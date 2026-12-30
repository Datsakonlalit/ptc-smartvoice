import re
from pathlib import Path
import pytest


def test_index_html_has_no_render_daily_detail_pane_reference():
    """Verify that renderDailyDetailPane is completely removed and replaced by renderDailyDetailPanel."""
    html_path = Path("tests/_built/index.html")
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")

    # Word boundary check: renderDailyDetailPane must not exist (only renderDailyDetailPanel is valid)
    assert not re.search(r"\brenderDailyDetailPane\b", content), "Found obsolete renderDailyDetailPane reference"
    assert "renderDailyDetailPanel" in content, "Missing renderDailyDetailPanel"
    assert "typeof renderDailyDetailPanel === \"function\"" in content, "Missing defensive typeof guard for renderDailyDetailPanel"


def test_preview_audio_does_not_auto_play():
    """Verify previewStudioAudio does not auto-play via Web Audio or HTML5 play()."""
    html_path = Path("tests/_built/index.html")
    content = html_path.read_text(encoding="utf-8")

    pos = content.find("function previewStudioAudio()")
    assert pos != -1
    preview_fn = content[pos:pos+4000]
    preview_code_no_comments = re.sub(r"//.*", "", preview_fn)

    # Must not contain auto-play executable calls
    assert "source.start(0)" not in preview_code_no_comments, "Web Audio auto-play source.start(0) should be removed"
    assert "player.play()" not in preview_code_no_comments, "HTML5 auto-play player.play() should be removed"

    # Must contain manual load into player
    assert "player.src = newUrl" in preview_fn
    assert "player.load()" in preview_fn
    assert "กดปุ่มเล่น (▶) เพื่อฟังเสียง" in preview_fn


def test_clock_synchronizes_timeline_marker():
    """Verify updateClock keeps the red line timeline marker in sync in real-time."""
    html_path = Path("tests/_built/index.html")
    content = html_path.read_text(encoding="utf-8")

    pos = content.find("function updateClock(")
    assert pos != -1
    clock_fn = content[pos:pos+1500]

    assert "updateCurrentTimeLine()" in clock_fn, "updateClock must call updateCurrentTimeLine() to keep red line in sync"


def test_safe_event_start_time_extraction():
    """Verify day view uses defensive getEvStartTime helper."""
    html_path = Path("tests/_built/index.html")
    content = html_path.read_text(encoding="utf-8")

    assert "const getEvStartTime = (ev) =>" in content
    assert "parseInt((st || \"00:00:00\").split(\":\")[0] || \"0\", 10)" in content


def test_deploy_parity():
    """Verify deploy_phase2 target file exists and is ready for sync when user commands."""
    dst = Path("deploy_phase2/static/index.html")
    assert dst.exists()
    assert dst.stat().st_size > 0
