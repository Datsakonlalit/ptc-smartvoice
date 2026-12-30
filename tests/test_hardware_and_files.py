import pytest
import os
import wave
from pathlib import Path
from fastapi.testclient import TestClient
from app.api.main import app


@pytest.fixture
def client():
    return TestClient(app)

# Task 1: Hardware Monitor Module Tests

def test_hardware_monitor_status_and_simulation():
    """Verify HardwareMonitor provides comprehensive status and supports simulation failure modes."""
    from app.hardware import hardware_monitor
    monitor = hardware_monitor.get_hardware_monitor()

    # Reset to normal simulated healthy state
    monitor.reset_simulation()
    status = monitor.get_status()

    assert "relay" in status
    assert "amp_power" in status
    assert "soundcard" in status
    assert "speaker_jack" in status
    assert "healthy" in status

    assert status["relay"]["match"] is True
    assert status["soundcard"]["ready"] is True
    assert status["speaker_jack"]["connected"] is True
    assert status["healthy"] is True

    # Simulate Jack Unplugged
    monitor.set_simulated_state(jack_connected=False)
    status_unplugged = monitor.get_status()
    assert status_unplugged["speaker_jack"]["connected"] is False
    assert status_unplugged["healthy"] is False

    # Simulate Relay Stuck / Mismatch
    monitor.reset_simulation()
    monitor.set_simulated_state(relay_stuck=True)
    status_stuck = monitor.get_status()
    assert status_stuck["relay"]["match"] is False
    assert status_stuck["healthy"] is False

    # Clean up
    monitor.reset_simulation()


def test_hardware_monitor_optional_pa7():
    """Verify PA7 input pin is strictly optional: absent PA7 reports without raising an error."""
    from app.hardware import hardware_monitor
    monitor = hardware_monitor.get_hardware_monitor()

    monitor.reset_simulation()
    # Default without external PA7 sensor
    status = monitor.get_status()
    assert status["amp_power"]["source"] in ("PA7_sensor", "relay_inferred")

    # Simulate external contact sensor detected (PA7=HIGH)
    monitor.set_simulated_state(pa7_value=1)
    status_pa7_on = monitor.get_status()
    assert status_pa7_on["amp_power"]["detected"] is True
    assert status_pa7_on["amp_power"]["source"] == "PA7_sensor"

    # Simulate sensor disconnected / not installed
    monitor.set_simulated_state(pa7_value=None)
    status_pa7_none = monitor.get_status()
    assert status_pa7_none["amp_power"]["source"] == "relay_inferred"

    monitor.reset_simulation()


def test_hardware_monitor_self_check():
    """Verify self_check examines all 5 required points: GPIO PA6, ALSA Card, Jack, FFmpeg, Disk."""
    from app.hardware import hardware_monitor
    monitor = hardware_monitor.get_hardware_monitor()
    monitor.reset_simulation()

    report = monitor.self_check()
    assert "status" in report
    assert "checks" in report

    checks = report["checks"]
    assert "gpio_pa6" in checks
    assert "alsa_card" in checks
    assert "speaker_jack" in checks
    assert "ffmpeg" in checks
    assert "disk_space" in checks

    for point in ("gpio_pa6", "alsa_card", "speaker_jack", "ffmpeg", "disk_space"):
        assert checks[point]["status"] in ("OK", "WARNING", "ERROR")
        assert "detail" in checks[point]


def test_generate_880hz_stereo_tone(tmp_path):
    """Verify generate_test_tone_wav creates a compliant 880Hz 16-bit 44.1kHz Stereo WAV."""
    from app.hardware import hardware_monitor
    monitor = hardware_monitor.get_hardware_monitor()

    out_file = tmp_path / "test_880hz.wav"
    generated_path = monitor.generate_test_tone_wav(out_file, frequency=880.0, duration=0.5, sample_rate=44100)

    assert os.path.exists(generated_path)
    assert os.path.getsize(generated_path) > 44

    with wave.open(generated_path, "rb") as wf:
        assert wf.getnchannels() == 2, "Must be Stereo (2 channels)"
        assert wf.getsampwidth() == 2, "Must be 16-bit PCM (2 bytes per sample)"
        assert wf.getframerate() == 44100, "Must be 44100 Hz"
        n_frames = wf.getnframes()
        duration = n_frames / 44100.0
        assert 0.45 <= duration <= 0.55


# Task 2: Hardware API Endpoints and Telemetry Integration Tests

def test_api_hardware_status(client):
    """Verify GET /api/hardware/status returns hardware monitor state."""
    res = client.get("/api/hardware/status")
    assert res.status_code == 200
    data = res.json()
    assert "healthy" in data
    assert "relay" in data
    assert "amp_power" in data
    assert "soundcard" in data
    assert "speaker_jack" in data


def test_api_test_relay(client):
    """Verify POST /api/hardware/test-relay commands relay ON and restores to OFF."""
    from app.hardware import gpio_relay
    relay = gpio_relay.get_relay()
    relay.turn_off()
    assert relay.is_on() is False

    # Execute test-relay (can pass test_duration=0.1 for fast unit testing)
    res = client.post("/api/hardware/test-relay", json={"duration": 0.2})
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    # Relay must be OFF after the test
    assert relay.is_on() is False


def test_api_test_speaker(client):
    """Verify POST /api/hardware/test-speaker generates 880Hz tone, energizes PA6, and restores PA6 to OFF."""
    from app.hardware import gpio_relay
    relay = gpio_relay.get_relay()
    relay.turn_off()

    res = client.post("/api/hardware/test-speaker", json={"duration": 0.3})
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["tone_freq"] == 880
    assert relay.is_on() is False


def test_api_self_check(client):
    """Verify GET /api/hardware/self-check evaluates 5 diagnostic points."""
    res = client.get("/api/hardware/self-check")
    assert res.status_code == 200
    data = res.json()
    assert "status" in data
    assert "checks" in data
    checks = data["checks"]
    for point in ("gpio_pa6", "alsa_card", "speaker_jack", "ffmpeg", "disk_space"):
        assert point in checks


# Task 3: Audio Preset Lifecycle Tests (Upload, Convert, Broadcast Binding, Safe Deletion)

def test_preset_audio_upload_and_conversion(client, tmp_path):
    """Verify POST /api/presets/upload converts uploaded audio to 44.1kHz Stereo WAV and saves in audio_presets/."""
    from app.hardware import hardware_monitor
    monitor = hardware_monitor.get_hardware_monitor()

    # Generate a small test tone as source
    src_wav = tmp_path / "raw_sound.wav"
    monitor.generate_test_tone_wav(src_wav, frequency=440.0, duration=0.8)

    with open(src_wav, "rb") as f:
        res = client.post(
            "/api/presets/upload",
            data={"title": "เสียงสัญญาณทดสอบ 440Hz"},
            files={"file": ("raw_sound.wav", f, "audio/wav")}
        )

    assert res.status_code == 200, f"Upload failed: {res.text}"
    data = res.json()
    assert "id" in data
    assert data["title"] == "เสียงสัญญาณทดสอบ 440Hz"
    assert "audio_path" in data
    assert data["audio_path"] is not None

    saved_path = Path(data["audio_path"])
    assert saved_path.exists(), f"File {saved_path} does not exist on disk"
    assert "audio_presets" in str(saved_path)

    # Inspect WAV properties
    with wave.open(str(saved_path), "rb") as wf:
        assert wf.getnchannels() == 2, "Converted file must be Stereo"
        assert wf.getsampwidth() == 2, "Converted file must be 16-bit PCM"
        assert wf.getframerate() == 44100, "Converted file must be 44100 Hz"


def test_preset_audio_deletion_safety_with_schedule_lock(client, tmp_path):
    """Verify preset file cannot be deleted while bound to a schedule, but is deleted when free."""
    from app.hardware import hardware_monitor
    from app.db import database

    monitor = hardware_monitor.get_hardware_monitor()
    src_wav = tmp_path / "lock_sound.wav"
    monitor.generate_test_tone_wav(src_wav, frequency=523.25, duration=0.6)

    # 1. Upload preset
    with open(src_wav, "rb") as f:
        res = client.post(
            "/api/presets/upload",
            data={"title": "เสียงสำหรับผูกตาราง"},
            files={"file": ("lock_sound.wav", f, "audio/wav")}
        )
    assert res.status_code == 200
    preset_data = res.json()
    preset_id = preset_data["id"]
    audio_path = Path(preset_data["audio_path"])
    assert audio_path.exists()

    # 2. Bind preset to a schedule in database
    sched_id = database.create_schedule(
        title="ตารางทดสอบเสียงประจำวัน",
        message="เสียงทดสอบผูกมัด",
        scheduled_time="2026-11-23 08:30:00",
        audio_path=str(audio_path),
        preset_id=preset_id,
    )

    # 3. Attempt to delete preset while schedule is active -> MUST FAIL (HTTP 400)
    del_res = client.delete(f"/api/presets/{preset_id}")
    assert del_res.status_code == 400
    assert "ตารางเวลาใช้งานอยู่" in del_res.json()["detail"]
    assert audio_path.exists(), "File must NOT be deleted while locked by schedule"

    # 4. Remove schedule, then delete preset -> MUST SUCCEED and remove physical file
    database.delete_schedule(sched_id)
    del_res2 = client.delete(f"/api/presets/{preset_id}")
    assert del_res2.status_code == 200
    assert del_res2.json()["success"] is True

    # Physical file must be gone
    assert not audio_path.exists(), "Physical file must be deleted from audio_presets/ upon preset deletion"


def test_frontend_hardware_and_audio_ui():
    """Verify frontend HTML contains hardware test buttons, telemetry badges, and audio upload controls."""
    html_path = Path("tests/_built/index.html")
    assert html_path.exists()
    content = html_path.read_text(encoding="utf-8")

    # 3 Tactile Hardware Test Buttons
    assert 'id="btnTestRelay"' in content, "Missing btnTestRelay"
    assert 'id="btnTestSpeaker"' in content, "Missing btnTestSpeaker"
    assert 'id="btnSelfCheck"' in content, "Missing btnSelfCheck"

    # Hardware Telemetry Badges
    assert 'id="hwStatusRelayPA6"' in content, "Missing hwStatusRelayPA6 badge"
    assert 'id="hwStatusAmpPA7"' in content, "Missing hwStatusAmpPA7 badge"
    assert 'id="hwStatusAlsaCard"' in content, "Missing hwStatusAlsaCard badge"
    assert 'id="hwStatusJackSense"' in content, "Missing hwStatusJackSense badge"

    # JS test functions
    assert "testHardwareRelay" in content, "Missing testHardwareRelay function"
    assert "testHardwareSpeaker" in content, "Missing testHardwareSpeaker function"
    assert "runHardwareSelfCheck" in content, "Missing runHardwareSelfCheck function"

    # Audio Preset Upload Controls
    assert 'id="presetAudioFileInput"' in content, "Missing presetAudioFileInput"
    assert 'id="btnUploadAudioPreset"' in content, "Missing btnUploadAudioPreset"
    assert "uploadCustomAudioPreset" in content, "Missing uploadCustomAudioPreset function"


