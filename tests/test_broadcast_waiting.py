"""Making the voice can take minutes. Meanwhile the first announcement must be visible, and a second press must say why it waits."""

import asyncio
import time

import pytest
from fastapi import HTTPException

from app.api import main as api
from app.audio import tts_thai
from app.scheduler import scheduler_engine


@pytest.fixture
def engine(monkeypatch):
    engine = scheduler_engine.get_scheduler_engine()
    monkeypatch.setattr(engine, "preparing", None)
    return engine


def test_second_press_explains_the_wait(engine):
    assert engine.get_realtime_status()["preparing"] is None
    engine.preparing = ("ทดสอบ", time.monotonic() - 45)
    assert engine.get_realtime_status()["preparing"] == {"text": "ทดสอบ", "seconds": 45}

    async def press_again():
        async with api._broadcast_submit_lock:
            api._ensure_pa_idle(engine)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(press_again())
    assert refused.value.status_code == 409
    assert "45 วินาทีแล้ว" in refused.value.detail and "ไม่ต้องกดซ้ำ" in refused.value.detail


def test_a_silent_voice_service_is_tried_once_and_then_left_alone_for_longer(monkeypatch, tmp_path):
    import edge_tts

    calls = []

    class Silent:
        def __init__(self, *args, **kwargs):
            calls.append(1)

        async def save(self, _path):
            raise asyncio.TimeoutError

    monkeypatch.setattr(edge_tts, "Communicate", Silent)
    monkeypatch.setattr(tts_thai, "_EDGE_VOICE_COOLDOWN", {})
    monkeypatch.setattr(tts_thai, "_EDGE_FAILURES", {})
    monkeypatch.setattr(tts_thai.config, "AUDIO_CACHE_DIR", tmp_path)
    make = lambda: asyncio.run(tts_thai._synthesize_edge_tts_single("ทดสอบ", "v", "+0%", tmp_path / "a.wav", "+0Hz"))
    rests = []
    for _ in range(4):
        assert make() == (False, False)
        rests.append(round((tts_thai._EDGE_VOICE_COOLDOWN["v"] - time.time()) / 60))
        assert make() == (False, False)  # resting: the service is not asked
        tts_thai._EDGE_VOICE_COOLDOWN["v"] = 0
    assert len(calls) == 4 and rests == [2, 10, 30, 30]
