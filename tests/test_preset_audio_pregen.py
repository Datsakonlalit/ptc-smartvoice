import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.db import database


def test_preset_audio_status_columns_and_defaults():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        database.init_db(db_path)

        pid = database.create_preset(
            title="ทดสอบสถานะ",
            text="สวัสดีครับ",
            db_path=db_path,
        )
        preset = database.get_preset(pid, db_path=db_path)
        assert preset is not None
        assert preset["audio_status"] == "pending"
        assert preset["audio_error"] is None
        assert preset["audio_revision"] == 1

        ok = database.update_preset(
            pid,
            db_path=db_path,
            audio_status="ready",
            duration=4.5,
            audio_error=None,
            audio_revision=2,
        )
        assert ok is True
        updated = database.get_preset(pid, db_path=db_path)
        assert updated["audio_status"] == "ready"
        assert updated["duration"] == 4.5
        assert updated["audio_revision"] == 2


def test_single_flight_deduplication():
    from app.audio import preset_pregen

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        database.init_db(db_path)
        pid = database.create_preset(title="P1", text="ประกาศทดสอบ", db_path=db_path)

        fake_wav = Path(tmp) / "fake.wav"
        fake_wav.write_bytes(b"RIFF" + b"\x00" * 12000)

        synth_calls = 0

        def slow_synth(**kwargs):
            nonlocal synth_calls
            synth_calls += 1
            import time
            time.sleep(0.15)
            return {
                "audio_path": str(fake_wav),
                "audio_duration": 3.2,
                "audio_size": 12004,
                "audio_hash": "abc",
                "engine_used": "edge-tts",
                "is_valid": True,
            }

        async def run_test():
            with patch("app.audio.tts_thai.synthesize_announcement", side_effect=slow_synth):
                t1 = asyncio.create_task(preset_pregen.ensure_preset_audio_ready(pid, db_path=db_path))
                t2 = asyncio.create_task(preset_pregen.ensure_preset_audio_ready(pid, db_path=db_path))
                r1, r2 = await asyncio.gather(t1, t2)
                assert synth_calls == 1
                assert r1["audio_path"] == str(fake_wav)
                assert r2["audio_path"] == str(fake_wav)

        asyncio.run(run_test())
        p = database.get_preset(pid, db_path=db_path)
        assert p["audio_status"] == "ready"
        assert p["duration"] == 3.2


def test_revision_guard_prevents_stale_status_overwrite():
    from app.audio import preset_pregen

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        database.init_db(db_path)
        pid = database.create_preset(title="P2", text="ข้อความที่ 1", db_path=db_path, audio_revision=1)
        fake_wav = Path(tmp) / "fake2.wav"
        fake_wav.write_bytes(b"RIFF" + b"\x00" * 12000)

        def bump_mid_synth(**kwargs):
            database.update_preset(pid, db_path=db_path, text="ข้อความที่ 2", audio_status="pending", audio_revision=2)
            return {
                "audio_path": str(fake_wav),
                "audio_duration": 2.0,
                "audio_size": 12004,
                "audio_hash": "old",
                "engine_used": "edge-tts",
                "is_valid": True,
            }

        async def run_test():
            with patch("app.audio.tts_thai.synthesize_announcement", side_effect=bump_mid_synth):
                await preset_pregen._synthesize_preset_revision(pid, expected_revision=1, db_path=db_path)

        asyncio.run(run_test())
        p = database.get_preset(pid, db_path=db_path)
        assert p["audio_revision"] == 2
        assert p["audio_status"] == "pending"


def test_shared_cache_path_detection():
    from app.audio import preset_pregen

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        database.init_db(db_path)
        p1 = database.create_preset(title="A", text="ข้อความซ้ำ", db_path=db_path)
        p2 = database.create_preset(title="B", text="ข้อความซ้ำ", db_path=db_path)
        p3 = database.create_preset(title="C", text="ข้อความอื่น", db_path=db_path)

        c1 = preset_pregen.resolve_preset_cache_path(database.get_preset(p1, db_path=db_path))
        c3 = preset_pregen.resolve_preset_cache_path(database.get_preset(p3, db_path=db_path))
        assert c1 is not None and c3 is not None
        assert c1 != c3
        assert preset_pregen.is_cache_path_shared(c1, exclude_preset_id=p1, db_path=db_path) is True
        assert preset_pregen.is_cache_path_shared(c3, exclude_preset_id=p3, db_path=db_path) is False


def test_api_preset_create_title_only_edit_and_audio_serve(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.main import app
    from app.core import config

    db_path = tmp_path / "api_test.db"
    database.init_db(db_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)

    fake_wav = tmp_path / "preset_audio.wav"
    fake_wav.write_bytes(b"RIFF" + b"\x00" * 12000)

    enqueue_calls = []

    def fake_enqueue(pid, status_callback=None, db_path=None):
        enqueue_calls.append(pid)
        return None

    async def fake_ensure(pid, status_callback=None, db_path=None):
        database.update_preset(pid, db_path=db_path, audio_status="ready", duration=5.0)
        return {"audio_path": str(fake_wav), "audio_duration": 5.0}

    monkeypatch.setattr("app.audio.preset_pregen.enqueue_preset_pregen", fake_enqueue)
    monkeypatch.setattr("app.audio.preset_pregen.ensure_preset_audio_ready", fake_ensure)

    with TestClient(app) as client:
        res = client.post("/api/presets", json={
            "title": "ทดสอบ",
            "text": "แจ้งเตือนทดสอบระบบ",
            "voice": "female",
            "speed": "1.00x",
            "use_chime": True,
            "repeats": 1,
            "use_outro": True,
        })
        assert res.status_code == 200
        created = res.json()
        pid = created["id"]
        assert pid in enqueue_calls

        database.update_preset(pid, audio_status="ready", duration=5.0)
        enqueue_calls.clear()
        res_edit_title = client.put(f"/api/presets/{pid}", json={"title": "ทดสอบเปลี่ยนชื่อ"})
        assert res_edit_title.status_code == 200
        edited = res_edit_title.json()
        assert edited["audio_status"] == "ready"
        assert edited["audio_revision"] == 1
        assert enqueue_calls == []

        res_edit_text = client.put(f"/api/presets/{pid}", json={"text": "ข้อความใหม่ที่แก้ไข"})
        assert res_edit_text.status_code == 200
        edited2 = res_edit_text.json()
        assert edited2["audio_revision"] == 2
        assert edited2["audio_status"] == "pending"
        assert pid in enqueue_calls

        res_audio = client.get(f"/api/presets/{pid}/audio")
        assert res_audio.status_code == 200
        assert res_audio.headers["content-type"].startswith("audio/wav")

        res_regen = client.post(f"/api/presets/{pid}/regenerate")
        assert res_regen.status_code == 200
        assert res_regen.json()["audio_revision"] == 3


def test_frontend_has_audio_status_badge_and_unified_playback():
    html = Path("tests/_built/index.html").read_text(encoding="utf-8")
    assert "renderPresetAudioStatusBadge" in html
    assert "updatePresetAudioStatusDom" in html
    assert "preset_audio_status" in html
    assert "regeneratePresetAudio" in html
    start = html.index("async function playPresetInBrowser")
    end = html.index("function togglePresetAudioPreview")
    fn_body = html[start:end]
    assert "/api/presets/${presetId}/audio" in fn_body
    assert "/api/tts/preview" not in fn_body


def test_reconcile_on_startup_handles_pending_stale_and_missing_audio_files(tmp_path, monkeypatch):
    from app.audio import preset_pregen

    db_path = tmp_path / "reconcile.db"
    database.init_db(db_path)

    p_pending = database.create_preset(title="PendingTTS", text="รอสร้าง", db_path=db_path, audio_status="pending")
    p_stale = database.create_preset(title="StaleTTS", text="ค้างอยู่", db_path=db_path, audio_status="generating")
    p_missing_file = database.create_preset(
        title="MissingWav",
        text="",
        is_audio_file=1,
        audio_path=str(tmp_path / "does_not_exist.wav"),
        duration=30.0,
        audio_status="ready",
        db_path=db_path,
    )

    enqueued = []

    def fake_enqueue(pid, status_callback=None, db_path=None):
        enqueued.append(pid)
        return None

    monkeypatch.setattr(preset_pregen, "enqueue_preset_pregen", fake_enqueue)

    asyncio.run(preset_pregen.reconcile_presets_on_startup(db_path=db_path))

    assert p_pending in enqueued
    assert p_stale in enqueued
    assert database.get_preset(p_stale, db_path=db_path)["audio_status"] == "pending"
    missing_row = database.get_preset(p_missing_file, db_path=db_path)
    assert missing_row["audio_status"] == "error"
    assert missing_row["audio_error"]


def test_api_presets_list_flags_missing_uploaded_audio_file(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.main import app
    from app.core import config

    db_path = tmp_path / "list_test.db"
    database.init_db(db_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)

    pid = database.create_preset(
        title="MissingAudio",
        text="",
        is_audio_file=1,
        audio_path=str(tmp_path / "missing.wav"),
        duration=12.0,
        audio_status="ready",
        db_path=db_path,
    )

    with TestClient(app) as client:
        res = client.get("/api/presets")
        assert res.status_code == 200
        items = res.json()
        target = next(x for x in items if x["id"] == pid)
        assert target["audio_status"] == "error"


def test_frontend_badge_respects_error_for_uploaded_audio():
    html = Path("tests/_built/index.html").read_text(encoding="utf-8")
    start = html.index("function renderPresetAudioStatusBadge(p)")
    end = html.index("function updatePresetAudioStatusDom(payload)")
    fn_body = html[start:end]
    assert 'const status = isAudio ? "ready"' not in fn_body


def test_studio_scalable_preset_picker_and_header_actions():
    html = Path("tests/_built/index.html").read_text(encoding="utf-8")
    assert 'id="studioPresetPickerBtn"' in html
    assert 'id="studioPresetPickerPopover"' in html
    assert 'id="studioPresetPickerSearch"' in html
    assert 'id="studioPresetPickerList"' in html
    assert "toggleStudioPresetPicker" in html
    assert "filterStudioPresetPicker" in html
    start = html.index("function renderStudioPresetChips()")
    end = html.index("async function loadStudioPresetChips()")
    fn_body = html[start:end]
    assert ".slice(0, 4)" in fn_body
