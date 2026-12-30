import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from fastapi.testclient import TestClient

from app.api.main import app
from app.audio.audio_driver import AudioDriver
from app.audio.tts_thai import (
    BROADCAST_VOICE_EQ_FILTER,
    LOUDNORM_FILTER,
    _EDGE_SYNTH_LOCK,
    assemble_audio_sequence,
    check_audio_volume,
)
from app.core import config
from app.db import database
from app.scheduler.scheduler_engine import SchedulerEngine


def test_audio_driver_master_volume_default_and_clamp():
    drv = AudioDriver()
    assert drv.get_master_volume() == 80
    assert drv.set_master_volume(-10) == 0
    assert drv.get_master_volume() == 0
    assert drv.set_master_volume(150) == 100
    assert drv.get_master_volume() == 100
    assert drv.set_master_volume(75) == 75
    assert drv.get_master_volume() == 75


def test_app_settings_master_volume_persistence_and_clamp(tmp_path):
    db_file = tmp_path / "test_vol.db"
    database.init_db(db_path=db_file)
    initial = database.get_app_settings(db_path=db_file)
    assert initial["master_volume"] == 80

    saved_low = database.save_app_settings({"master_volume": -5}, db_path=db_file)
    assert saved_low["master_volume"] == 0

    saved_high = database.save_app_settings({"master_volume": 150}, db_path=db_file)
    assert saved_high["master_volume"] == 100

    saved_ok = database.save_app_settings({"master_volume": 65}, db_path=db_file)
    assert saved_ok["master_volume"] == 65


def test_schedule_auto_disable_days_7_30_and_forever(tmp_path):
    db_file = tmp_path / "test_sched_days.db"
    database.init_db(db_path=db_file)
    now = datetime.now()
    future_time = (now + timedelta(hours=1)).isoformat()

    id_7 = database.create_schedule(
        title="ประกาศ 7 วัน",
        message="ทดสอบ 7 วัน",
        scheduled_time=future_time,
        auto_disable_days=7,
        skip_guard=True,
        db_path=db_file,
    )
    id_30 = database.create_schedule(
        title="ประกาศ 30 วัน",
        message="ทดสอบ 30 วัน",
        scheduled_time=future_time,
        auto_disable_days=30,
        skip_guard=True,
        db_path=db_file,
    )
    id_0 = database.create_schedule(
        title="ประกาศตลอดไป",
        message="ทดสอบตลอดไป",
        scheduled_time=future_time,
        auto_disable_days=0,
        skip_guard=True,
        db_path=db_file,
    )

    assert database.get_schedule(id_7, db_path=db_file)["auto_disable_days"] == 7
    assert database.get_schedule(id_30, db_path=db_file)["auto_disable_days"] == 30
    assert database.get_schedule(id_0, db_path=db_file)["auto_disable_days"] == 0

    conn = database.get_db_connection(db_file)
    ten_days_ago = (now - timedelta(days=10)).isoformat()
    conn.execute("UPDATE schedules SET created_at = ? WHERE id IN (?, ?, ?)", (ten_days_ago, id_7, id_30, id_0))
    conn.commit()
    conn.close()

    engine = SchedulerEngine(db_path=db_file)
    schedules = database.list_schedules(db_path=db_file)
    assert len(schedules) == 3

    import asyncio
    asyncio.run(engine.check_schedules_tick(simulated_now=now))

    assert database.get_schedule(id_7, db_path=db_file)["is_enabled"] == 0
    assert database.get_schedule(id_30, db_path=db_file)["is_enabled"] == 1
    assert database.get_schedule(id_0, db_path=db_file)["is_enabled"] == 1

    conn = database.get_db_connection(db_file)
    thirty_one_days_ago = (now - timedelta(days=31)).isoformat()
    conn.execute("UPDATE schedules SET created_at = ? WHERE id IN (?, ?)", (thirty_one_days_ago, id_30, id_0))
    conn.commit()
    conn.close()

    asyncio.run(engine.check_schedules_tick(simulated_now=now))

    assert database.get_schedule(id_30, db_path=db_file)["is_enabled"] == 0
    assert database.get_schedule(id_0, db_path=db_file)["is_enabled"] == 1


def test_alimiter_filter_syntax_with_ffmpeg(tmp_path):
    assert "alimiter=limit=-1.5dB" in BROADCAST_VOICE_EQ_FILTER
    assert "alimiter=limit=-1.5dB" in LOUDNORM_FILTER
    if not shutil.which("ffmpeg"):
        return
    out_wav = tmp_path / "limited.wav"
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=1000:duration=0.3",
            "-af",
            LOUDNORM_FILTER,
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert out_wav.exists()


def test_in_file_volume_boost_and_attenuation_without_clipping(tmp_path):
    if not shutil.which("ffmpeg"):
        return
    src_wav = tmp_path / "src.wav"
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5:sample_rate=44100",
            "-af",
            "volume=0.35",
            "-c:a",
            "pcm_s16le",
            str(src_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    wav_quiet = tmp_path / "out_40.wav"
    wav_std = tmp_path / "out_80.wav"
    wav_max = tmp_path / "out_100.wav"

    assert assemble_audio_sequence([src_wav], wav_quiet, use_loudnorm=True, volume_percent=40)
    assert assemble_audio_sequence([src_wav], wav_std, use_loudnorm=True, volume_percent=80)
    assert assemble_audio_sequence([src_wav], wav_max, use_loudnorm=True, volume_percent=100)

    vol_quiet = check_audio_volume(wav_quiet)
    vol_std = check_audio_volume(wav_std)
    vol_max = check_audio_volume(wav_max)

    assert vol_quiet < vol_std
    assert vol_max > vol_std
    assert vol_max <= -0.8


def test_zero_percent_volume_silences_speech_and_chimes_without_error(tmp_path, monkeypatch):
    from app.audio import tts_thai

    db_file = tmp_path / "test_zero_vol.db"
    database.init_db(db_path=db_file)
    database.save_app_settings({"master_volume": 0}, db_path=db_file)
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "AUDIO_CACHE_DIR", tmp_path / "cache")

    raw_speech = tmp_path / "raw_speech.wav"
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=0.6:sample_rate=44100",
            "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", str(raw_speech),
        ],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr

    async def fake_edge(*args, **kwargs):
        out_wav = Path(args[3])
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(raw_speech, out_wav)
        return True, False

    monkeypatch.setattr(tts_thai, "_synthesize_edge_tts", fake_edge)

    out_res = tts_thai.synthesize_announcement(
        text="ทดสอบความดังศูนย์เปอร์เซ็นต์",
        voice="female",
        speed="1.00x",
        use_chime=True,
        repeats=1,
        use_outro=True,
    )
    assert out_res["is_valid"] is True
    assert check_audio_volume(Path(out_res["audio_path"])) < -60.0


def test_ui_has_step_5_volume_buttons():
    html = Path("tests/_built/index.html").read_text(encoding="utf-8")
    assert "stepMasterVolume(-5)" in html
    assert "stepMasterVolume(5)" in html


def test_smart_relay_hold_5_minutes_and_tts_lock(tmp_path):
    assert config.RELAY_HOLD_GAP_SECONDS >= 300
    assert _EDGE_SYNTH_LOCK is not None

    db_file = tmp_path / "test_hold.db"
    database.init_db(db_path=db_file)
    now = datetime.now()
    in_4_min = now + timedelta(minutes=4)
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    database.create_schedule(
        title="งานวันอื่น",
        message="ไม่ควรเปิดไฟค้าง",
        scheduled_time=in_4_min.isoformat(),
        repeat_pattern="once",
        specific_date=tomorrow,
        skip_guard=True,
        db_path=db_file,
    )
    engine = SchedulerEngine(db_path=db_file)
    assert engine._check_smart_relay_hold() is False

    database.create_schedule(
        title="งานอีก 4 นาที",
        message="ควรเปิดไฟค้างต่อเนื่อง",
        scheduled_time=in_4_min.isoformat(),
        repeat_pattern="daily",
        skip_guard=True,
        db_path=db_file,
    )
    assert engine._check_smart_relay_hold() is True


def test_api_settings_master_volume_roundtrip():
    with TestClient(app) as client:
        orig = client.get("/api/system/settings").json()
        try:
            res = client.post(
                "/api/system/settings",
                json={
                    "prewarm_seconds": orig["prewarm_seconds"],
                    "cooldown_seconds": orig["cooldown_seconds"],
                    "default_voice": orig["default_voice"],
                    "default_speed": orig["default_speed"],
                    "default_use_chime": orig["default_use_chime"],
                    "default_use_outro": orig["default_use_outro"],
                    "master_volume": 65,
                },
            )
            assert res.status_code == 200
            assert res.json()["master_volume"] == 65
        finally:
            client.post("/api/system/settings", json=orig)
