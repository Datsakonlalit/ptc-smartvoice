import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import time
import wave

import pytest
from fastapi.testclient import TestClient

from app.api import main as api_main
from app.audio import tts_thai
from app.db import database
from app.hardware import rtc_time
from app.scheduler import scheduler_engine
from app.scheduler.scheduler_engine import SchedulerEngine, SystemState
from app.services.node_hub import NodeHub


class DummyWS:
    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict] = []

    async def close(self, code: int = 1000) -> None:
        self.closed = True

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class DummyRelay:
    def __init__(self) -> None:
        self._on = False
        self.pin_name = "PA20"
        self.turn_off_calls = 0

    def is_on(self) -> bool:
        return self._on

    def turn_on(self) -> bool:
        self._on = True
        return True

    def turn_off(self) -> bool:
        self._on = False
        self.turn_off_calls += 1
        return True

    def force_off(self) -> bool:
        return self.turn_off()

    def read_back(self) -> int:
        return 1 if self._on else 0

    def cancel_auto_off_timer(self) -> None:
        pass


class DummyAudioDriver:
    def __init__(self) -> None:
        self._playing = False

    def is_playing(self) -> bool:
        return self._playing

    def play_zero_pcm_warm(self, duration: float = 0.05) -> None:
        pass

    def play_wav(self, path: str) -> None:
        self._playing = False

    def stop_audio(self) -> None:
        self._playing = False


def _make_dummy_wav(path: Path, duration_sec: float = 0.2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 16000
    nframes = int(sr * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * nframes)
    return path


def _setup_api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispatch_only: bool = True):
    db_file = tmp_path / "test_pa.db"
    database.init_db(db_file)
    cache_dir = tmp_path / "audio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(database.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "DB_PATH", db_file)
    monkeypatch.setattr(api_main.config, "AUDIO_CACHE_DIR", cache_dir)
    monkeypatch.setattr(
        api_main.config,
        "load_runtime_config",
        lambda: {
            "api_key": "",
            "node_token": "test-tok",
            "mode": "master",
            "dispatch_only": dispatch_only,
        },
    )

    relay = DummyRelay()
    audio_drv = DummyAudioDriver()
    engine = SchedulerEngine(
        relay=relay,
        audio_driver=audio_drv,
        db_path=db_file,
        prewarm_seconds=5.0,
        cooldown_seconds=1.0,
        dispatch_only=dispatch_only,
    )
    hub = NodeHub()

    monkeypatch.setattr(api_main.scheduler_engine, "get_scheduler_engine", lambda: engine)
    monkeypatch.setattr(api_main.gpio_relay, "get_relay", lambda: relay)
    monkeypatch.setattr(api_main.audio_driver, "get_audio_driver", lambda: audio_drv)
    monkeypatch.setattr(api_main, "get_node_hub", lambda: hub)
    api_main._RECENT_REQUEST_IDS.clear()
    return db_file, cache_dir, engine, hub, relay


# ---------------------------------------------------------------------------
# A) CRITICAL Chaos Fixes
# ---------------------------------------------------------------------------


def test_instant_broadcast_aborts_when_emergency_stop_fires_during_tts(tmp_path, monkeypatch):
    _, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "aborted.wav")
    ws1 = DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)

        def _slow_tts(**kwargs):
            # Simulate Emergency Stop firing mid-synthesis
            engine.emergency_epoch += 1
            return {
                "audio_path": str(wav_file),
                "audio_duration": 1.0,
                "audio_hash": "a" * 64,
            }

        monkeypatch.setattr(api_main.tts_thai, "synthesize_announcement", _slow_tts)
        engine_triggered = False

        async def _fake_trigger(**kwargs):
            nonlocal engine_triggered
            engine_triggered = True
            return True

        monkeypatch.setattr(engine, "trigger_instant_broadcast", _fake_trigger)

        class _FakeReq:
            headers = {"x-request-id": "req-abort-1"}

        req_body = api_main.InstantBroadcastRequest(text="ทดสอบหยุดฉุกเฉิน")
        res = await api_main.trigger_instant_broadcast(req_body, _FakeReq())
        assert res["success"] is False
        assert res.get("aborted") is True
        assert not any(m.get("cmd") == "play_now" for m in ws1.sent)
        assert engine_triggered is False

    asyncio.run(_run())


def test_instant_broadcast_double_click_same_request_id_in_flight_returns_409(tmp_path, monkeypatch):
    _, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "double.wav")
    ws1 = DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)

        def _slow_tts(**kwargs):
            time.sleep(0.15)
            return {
                "audio_path": str(wav_file),
                "audio_duration": 1.0,
                "audio_hash": "b" * 64,
            }

        monkeypatch.setattr(api_main.tts_thai, "synthesize_announcement", _slow_tts)

        class _FakeReq:
            headers = {"x-request-id": "same-click-id"}

        req_body = api_main.InstantBroadcastRequest(text="ทดสอบกดเบิ้ล")
        t1 = asyncio.create_task(api_main.trigger_instant_broadcast(req_body, _FakeReq()))
        await asyncio.sleep(0.03)

        with pytest.raises(api_main.HTTPException) as exc_info:
            await api_main.trigger_instant_broadcast(req_body, _FakeReq())
        assert exc_info.value.status_code == 409

        r1 = await t1
        assert r1["success"] is True
        play_cmds = [m for m in ws1.sent if m.get("cmd") == "play_now"]
        assert len(play_cmds) == 1

    asyncio.run(_run())


def test_pa_broadcast_concurrent_double_click_returns_409(tmp_path, monkeypatch):
    _, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "testpa.wav")
    ws1 = DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)

        def _slow_tts(**kwargs):
            time.sleep(0.15)
            return {
                "audio_path": str(wav_file),
                "audio_duration": 1.0,
                "audio_hash": "c" * 64,
            }

        monkeypatch.setattr(api_main.tts_thai, "synthesize_announcement", _slow_tts)

        class _FakeReq1:
            headers = {"x-request-id": "testpa-1"}

        class _FakeReq2:
            headers = {"x-request-id": "testpa-2"}

        req_body = api_main.TestBroadcastPARequest(text="ทดสอบลำโพง")
        t1 = asyncio.create_task(api_main.test_pa_broadcast(req_body, _FakeReq1()))
        await asyncio.sleep(0.03)

        with pytest.raises(api_main.HTTPException) as exc_info:
            await api_main.test_pa_broadcast(req_body, _FakeReq2())
        assert exc_info.value.status_code == 409

        r1 = await t1
        assert r1["success"] is True
        play_cmds = [m for m in ws1.sent if m.get("cmd") == "play_now"]
        assert len(play_cmds) == 1

    asyncio.run(_run())


def test_hardware_test_relay_and_speaker_reject_when_pa_busy(tmp_path, monkeypatch):
    _, _, engine, _, relay = _setup_api_env(tmp_path, monkeypatch, dispatch_only=False)
    engine.current_state = SystemState.BROADCASTING
    relay.turn_on()
    initial_off_calls = relay.turn_off_calls

    client = TestClient(api_main.app)
    r_relay = client.post("/api/hardware/test-relay", json={"duration": 0.1})
    assert r_relay.status_code == 409
    assert relay.is_on() is True
    assert relay.turn_off_calls == initial_off_calls

    r_spk = client.post("/api/hardware/test-speaker", json={"duration": 0.1, "frequency": 880})
    assert r_spk.status_code == 409
    assert relay.is_on() is True
    assert relay.turn_off_calls == initial_off_calls


def test_process_queued_broadcast_unhandled_error_releases_relay_state_and_future(tmp_path, monkeypatch):
    db_file = tmp_path / "deadlock.db"
    database.init_db(db_file)
    relay = DummyRelay()
    audio_drv = DummyAudioDriver()
    engine = SchedulerEngine(
        relay=relay,
        audio_driver=audio_drv,
        db_path=db_file,
        prewarm_seconds=0.0,
        cooldown_seconds=0.1,
        dispatch_only=False,
    )

    def _boom(**kwargs):
        raise RuntimeError("offline_tts_failed")

    monkeypatch.setattr(scheduler_engine.tts_thai, "synthesize_announcement", _boom)

    async def _run():
        relay.turn_on()
        fut = asyncio.get_running_loop().create_future()
        item = {
            "type": "schedule",
            "schedule": {
                "id": 42,
                "title": "Missing Audio Job",
                "message": "ทดสอบเน็ตล่ม",
                "audio_path": str(tmp_path / "does_not_exist.wav"),
                "audio_duration": 2.0,
            },
            "skip_prewarm": True,
            "future": fut,
        }
        await engine._process_queued_broadcast(item)
        assert fut.done() is True
        assert fut.result() is False
        assert relay.is_on() is False
        assert engine.current_job is None
        assert engine.current_state == SystemState.STANDBY

    asyncio.run(_run())


def test_check_schedules_tick_presynth_is_non_blocking_and_deduped(tmp_path, monkeypatch):
    db_file = tmp_path / "presynth.db"
    database.init_db(db_file)
    wav_out = _make_dummy_wav(tmp_path / "synth_done.wav")

    target_dt = datetime.now().replace(microsecond=0) + timedelta(seconds=30)
    database.create_schedule(
        title="PreSynth Job",
        message="ทดสอบสังเคราะห์พื้นหลัง",
        scheduled_time=target_dt,
        audio_duration=3.0,
        audio_path=str(tmp_path / "missing.wav"),
        skip_guard=True,
        db_path=db_file,
    )

    calls = 0

    def _slow_tts(**kwargs):
        nonlocal calls
        calls += 1
        time.sleep(0.35)
        return {"audio_path": str(wav_out), "audio_duration": 2.0, "audio_hash": "d" * 64}

    monkeypatch.setattr(scheduler_engine.tts_thai, "synthesize_announcement", _slow_tts)

    relay = DummyRelay()
    engine = SchedulerEngine(
        relay=relay,
        audio_driver=DummyAudioDriver(),
        db_path=db_file,
        prewarm_seconds=60.0,
        dispatch_only=False,
    )

    async def _run():
        t0 = time.monotonic()
        await engine.check_schedules_tick(simulated_now=target_dt - timedelta(seconds=40))
        elapsed = time.monotonic() - t0
        assert elapsed < 0.2, f"check_schedules_tick blocked for {elapsed:.3f}s"

        # Second tick should not spawn a duplicate pre-synth task
        await engine.check_schedules_tick(simulated_now=target_dt - timedelta(seconds=39))
        await asyncio.sleep(0.45)
        assert calls == 1
        engine.shutdown()

    asyncio.run(_run())


def test_safe_world_time_sync_skips_when_engine_not_standby(tmp_path, monkeypatch):
    _, _, engine, _, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    sync_calls = 0

    def _fake_sync():
        nonlocal sync_calls
        sync_calls += 1
        return True, datetime.now().isoformat()

    monkeypatch.setattr(rtc_time, "sync_time_from_http", _fake_sync)

    async def _run():
        engine.current_state = SystemState.WARMING_UP
        ran_busy = await api_main._run_safe_world_time_sync_once(engine)
        assert ran_busy is False
        assert sync_calls == 0

        engine.current_state = SystemState.STANDBY
        ran_idle = await api_main._run_safe_world_time_sync_once(engine)
        assert ran_idle is True
        assert sync_calls == 1

    asyncio.run(_run())


def test_tts_max_concurrency_capped_to_2_on_linux(monkeypatch):
    monkeypatch.setattr(tts_thai.config, "IS_WINDOWS", False)
    monkeypatch.setattr(tts_thai.config, "load_runtime_config", lambda: {})
    assert tts_thai._get_tts_max_concurrency() == 2

    # Even if runtime config asks for 4 on Linux, cap to 2 for 512MB RAM safety
    monkeypatch.setattr(tts_thai.config, "load_runtime_config", lambda: {"tts_max_concurrency": 4})
    assert tts_thai._get_tts_max_concurrency() == 2


# ---------------------------------------------------------------------------
# B) Must-Have Backend Features
# ---------------------------------------------------------------------------


def test_schedule_profiles_db_migration_and_api(tmp_path, monkeypatch):
    _, cache_dir, _, _, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "sched_prof.wav")
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kwargs: {"audio_path": str(wav_file), "audio_duration": 2.0, "audio_hash": "e" * 64},
    )

    client = TestClient(api_main.app)

    r_init = client.get("/api/schedule-profiles")
    assert r_init.status_code == 200
    data = r_init.json()
    assert data["active_profile"] == "ตารางเรียนปกติ"
    assert "ตารางเรียนปกติ" in data["profiles"]
    assert "ตารางสอบ" in data["profiles"]
    assert "วันกีฬาสี" in data["profiles"]

    future_time = (datetime.now() + timedelta(hours=2)).replace(microsecond=0).isoformat()
    r_create = client.post(
        "/api/schedules",
        json={
            "title": "ออดวันไหว้ครู",
            "message": "ขอเชิญนักเรียนเข้าหอประชุม",
            "scheduled_time": future_time,
            "profile_name": "วันไหว้ครู",
        },
    )
    assert r_create.status_code == 200
    assert r_create.json()["profile_name"] == "วันไหว้ครู"

    r_list = client.get("/api/schedule-profiles")
    assert "วันไหว้ครู" in r_list.json()["profiles"]

    r_act = client.post("/api/schedule-profiles/activate", json={"profile_name": "ตารางสอบ"})
    assert r_act.status_code == 200
    assert r_act.json()["active_profile"] == "ตารางสอบ"

    r_after = client.get("/api/schedule-profiles")
    assert r_after.json()["active_profile"] == "ตารางสอบ"


def test_scheduler_engine_filters_by_active_schedule_profile(tmp_path):
    db_file = tmp_path / "profile_filter.db"
    database.init_db(db_file)
    wav_file = _make_dummy_wav(tmp_path / "bell.wav")

    target_dt = datetime.now().replace(microsecond=0) + timedelta(minutes=10)
    id_normal = database.create_schedule(
        title="คาบเรียนปกติ",
        message="หมดคาบเรียน",
        scheduled_time=target_dt,
        audio_duration=2.0,
        audio_path=str(wav_file),
        profile_name="ตารางเรียนปกติ",
        skip_guard=True,
        db_path=db_file,
    )
    id_exam = database.create_schedule(
        title="ออดเริ่มสอบ",
        message="เริ่มทำข้อสอบ",
        scheduled_time=target_dt,
        audio_duration=2.0,
        audio_path=str(wav_file),
        profile_name="ตารางสอบ",
        skip_guard=True,
        db_path=db_file,
    )

    engine = SchedulerEngine(
        relay=DummyRelay(),
        audio_driver=DummyAudioDriver(),
        db_path=db_file,
        prewarm_seconds=60.0,
        dispatch_only=True,
    )

    async def _run():
        # Active profile defaults to ตารางเรียนปกติ
        triggered_normal = await engine.check_schedules_tick(simulated_now=target_dt - timedelta(seconds=30))
        ids_normal = [t["schedule"]["id"] for t in triggered_normal]
        assert ids_normal == [id_normal]

        # Switch to ตารางสอบ -> only exam schedule triggers
        database.set_active_schedule_profile("ตารางสอบ", db_path=db_file)
        triggered_exam = await engine.check_schedules_tick(simulated_now=target_dt - timedelta(seconds=29))
        ids_exam = [t["schedule"]["id"] for t in triggered_exam]
        assert ids_exam == [id_exam]
        engine.shutdown()

    asyncio.run(_run())


def test_schedule_multi_zone_target_nodes_create_update_and_dispatch(tmp_path, monkeypatch):
    _, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "multizone.wav")
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kwargs: {"audio_path": str(wav_file), "audio_duration": 2.0, "audio_hash": "f" * 64},
    )

    client = TestClient(api_main.app)
    future_time = (datetime.now() + timedelta(hours=3)).replace(microsecond=0).isoformat()
    r_create = client.post(
        "/api/schedules",
        json={
            "title": "ประกาศเฉพาะตึก 1-2",
            "message": "ทดสอบแยกโซน",
            "scheduled_time": future_time,
            "target_nodes": ["esp32-zone-1", "esp32-zone-2"],
        },
    )
    assert r_create.status_code == 200
    sched = r_create.json()
    assert json.loads(sched["target_nodes"]) == ["esp32-zone-1", "esp32-zone-2"]

    r_upd = client.put(
        f"/api/schedules/{sched['id']}",
        json={"target_nodes": ["esp32-zone-2", "esp32-zone-3"]},
    )
    assert r_upd.status_code == 200
    assert json.loads(r_upd.json()["target_nodes"]) == ["esp32-zone-2", "esp32-zone-3"]

    # Verify _dispatch_wav_to_online_nodes respects target_node_ids
    ws1, ws2, ws3 = DummyWS(), DummyWS(), DummyWS()

    async def _run():
        await hub.connect("esp32-zone-1", ws1)
        await hub.connect("esp32-zone-2", ws2)
        await hub.connect("esp32-zone-3", ws3)
        res = await api_main._dispatch_wav_to_online_nodes(
            wav_file,
            engine,
            target_node_ids=["esp32-zone-2", "esp32-zone-3"],
        )
        assert set(res.keys()) == {"esp32-zone-2", "esp32-zone-3"}
        assert len(ws1.sent) == 0
        assert any(m.get("cmd") == "play_now" for m in ws2.sent)
        assert any(m.get("cmd") == "play_now" for m in ws3.sent)

    asyncio.run(_run())


def test_instant_broadcast_multi_zone_target_nodes(tmp_path, monkeypatch):
    _, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "instant_mz.wav")
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kwargs: {"audio_path": str(wav_file), "audio_duration": 1.5, "audio_hash": "1" * 64},
    )

    ws1, ws2, ws3 = DummyWS(), DummyWS(), DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)
        await hub.connect("zone-2", ws2)
        await hub.connect("zone-3", ws3)

        class _FakeReq:
            headers = {"x-request-id": "mz-instant-1"}

        req_body = api_main.InstantBroadcastRequest(
            text="เรียกช่างยนต์ตึก 1 และ 3",
            target_nodes=["zone-1", "zone-3"],
        )
        res = await api_main.trigger_instant_broadcast(req_body, _FakeReq())
        assert res["success"] is True
        assert set(res["dispatched_nodes"].keys()) == {"zone-1", "zone-3"}
        assert any(m.get("cmd") == "play_now" for m in ws1.sent)
        assert len(ws2.sent) == 0
        assert any(m.get("cmd") == "play_now" for m in ws3.sent)

    asyncio.run(_run())


def test_boot_recovery_and_health_remote_summary_fields(tmp_path, monkeypatch):
    db_file, _, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    database.upsert_node("zone-1", "ตึกอำนวยการ", ip="192.168.1.101", db_path=db_file)
    database.upsert_node("zone-2", "ตึกช่างยนต์", ip="192.168.1.102", db_path=db_file)
    database.set_active_schedule_profile("ตารางสอบ", db_path=db_file)

    ws1 = DummyWS()

    async def _prep():
        await hub.connect("zone-1", ws1)
        await engine.recover_on_boot()

    asyncio.run(_prep())
    assert engine.boot_recovered_at is not None
    assert database.get_system_state("boot_recovered_at", db_path=db_file) == engine.boot_recovered_at

    client = TestClient(api_main.app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["boot_recovered_at"] == engine.boot_recovered_at
    assert h["active_schedule_profile"] == "ตารางสอบ"
    assert len(h["offline_nodes"]) == 1
    assert h["offline_nodes"][0]["node_id"] == "zone-2"
    assert h["offline_nodes"][0]["name"] == "ตึกช่างยนต์"

    r_sum = client.get("/api/remote/summary")
    assert r_sum.status_code == 200
    s = r_sum.json()
    assert s["boot_recovered_at"] == engine.boot_recovered_at
    assert s["active_schedule_profile"] == "ตารางสอบ"
    assert len(s["offline_nodes"]) == 1
    assert s["offline_nodes"][0]["node_id"] == "zone-2"
    assert s["offline_nodes"][0]["name"] == "ตึกช่างยนต์"


def test_instant_broadcast_concurrent_different_ids_blocked_by_submit_lock(tmp_path, monkeypatch):
    _, cache_dir, _, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "race_diff.wav")
    ws1 = DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)

        def _slow_tts(**kwargs):
            time.sleep(0.12)
            return {"audio_path": str(wav_file), "audio_duration": 1.0, "audio_hash": "2" * 64}

        monkeypatch.setattr(api_main.tts_thai, "synthesize_announcement", _slow_tts)

        class _ReqA:
            headers = {"x-request-id": "race-a"}

        class _ReqB:
            headers = {"x-request-id": "race-b"}

        req_body = api_main.InstantBroadcastRequest(text="ทดสอบกดพร้อมกัน 2 เครื่อง")
        results = await asyncio.gather(
            api_main.trigger_instant_broadcast(req_body, _ReqA()),
            api_main.trigger_instant_broadcast(req_body, _ReqB()),
            return_exceptions=True,
        )
        ok_count = sum(1 for r in results if isinstance(r, dict) and r.get("success") is True)
        err_409 = sum(1 for r in results if isinstance(r, api_main.HTTPException) and r.status_code == 409)
        assert ok_count == 1
        assert err_409 == 1
        assert len([m for m in ws1.sent if m.get("cmd") == "play_now"]) == 1

    asyncio.run(_run())


def test_scheduler_engine_passes_schedule_target_nodes_to_dispatcher(tmp_path, monkeypatch):
    db_file, cache_dir, engine, hub, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "sched_mz.wav")
    ws1, ws2, ws3 = DummyWS(), DummyWS(), DummyWS()

    async def _run():
        await hub.connect("zone-1", ws1)
        await hub.connect("zone-2", ws2)
        await hub.connect("zone-3", ws3)

        engine.set_broadcast_dispatcher(
            lambda wp, sched: api_main._dispatch_wav_to_online_nodes(
                wp,
                engine,
                prewarm_override=(sched or {}).get("_dispatch_prewarm_sec"),
                target_node_ids=database.parse_target_nodes((sched or {}).get("target_nodes")) or None,
            )
        )
        fut = asyncio.get_running_loop().create_future()
        item = {
            "type": "schedule",
            "schedule": {
                "id": 77,
                "title": "ออดเฉพาะตึก 2",
                "message": "ทดสอบโซน 2",
                "audio_path": str(wav_file),
                "audio_duration": 0.1,
                "target_nodes": json.dumps(["zone-2"]),
            },
            "skip_prewarm": True,
            "future": fut,
        }
        # Clear active jobs shortly after dispatch so dispatch-only wait finishes quickly
        async def _finish_node():
            await asyncio.sleep(0.05)
            hub.handle_node_event("zone-2", "playback_done", {})

        asyncio.create_task(_finish_node())
        await engine._process_queued_broadcast(item)
        assert fut.result() is True
        assert len(ws1.sent) == 0
        assert any(m.get("cmd") == "play_now" for m in ws2.sent)
        assert len(ws3.sent) == 0

    asyncio.run(_run())


def test_put_schedule_target_nodes_null_clears_back_to_all_zones(tmp_path, monkeypatch):
    _, cache_dir, _, _, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "clear_zones.wav")
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kwargs: {"audio_path": str(wav_file), "audio_duration": 2.0, "audio_hash": "3" * 64},
    )

    client = TestClient(api_main.app)
    future_time = (datetime.now() + timedelta(hours=4)).replace(microsecond=0).isoformat()
    r_create = client.post(
        "/api/schedules",
        json={
            "title": "ประกาศเฉพาะโซน",
            "message": "ทดสอบล้างโซน",
            "scheduled_time": future_time,
            "target_nodes": ["esp32-zone-1", "esp32-zone-2"],
        },
    )
    assert r_create.status_code == 200
    sched_id = r_create.json()["id"]
    assert json.loads(r_create.json()["target_nodes"]) == ["esp32-zone-1", "esp32-zone-2"]

    # Explicit null from web UI ("ทุกโซน (ทั้งหมด)") must clear target_nodes to ""
    r_clear = client.put(f"/api/schedules/{sched_id}", json={"target_nodes": None})
    assert r_clear.status_code == 200
    assert r_clear.json()["target_nodes"] == ""


def test_calendar_events_include_profile_name_and_target_nodes(tmp_path, monkeypatch):
    _, cache_dir, _, _, _ = _setup_api_env(tmp_path, monkeypatch, dispatch_only=True)
    wav_file = _make_dummy_wav(cache_dir / "cal_fields.wav")
    monkeypatch.setattr(
        api_main.tts_thai,
        "synthesize_announcement",
        lambda **kwargs: {"audio_path": str(wav_file), "audio_duration": 2.0, "audio_hash": "4" * 64},
    )

    client = TestClient(api_main.app)
    today_dt = (datetime.now() + timedelta(hours=1)).replace(microsecond=0)
    r_create = client.post(
        "/api/schedules",
        json={
            "title": "ออดสอบตึก 2",
            "message": "เริ่มทำข้อสอบ",
            "scheduled_time": today_dt.isoformat(),
            "profile_name": "ตารางสอบ",
            "target_nodes": ["esp32-zone-2"],
        },
    )
    assert r_create.status_code == 200

    today_str = today_dt.strftime("%Y-%m-%d")
    r_cal = client.get(f"/api/schedules/calendar?start_date={today_str}&end_date={today_str}")
    assert r_cal.status_code == 200
    events = r_cal.json()
    assert len(events) >= 1
    ev = next(e for e in events if e["title"] == "ออดสอบตึก 2")
    assert ev["profile_name"] == "ตารางสอบ"
    assert json.loads(ev["target_nodes"]) == ["esp32-zone-2"]


