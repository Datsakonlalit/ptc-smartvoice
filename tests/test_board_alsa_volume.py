from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.main import app
from app.audio.audio_driver import AudioDriver


client = TestClient(app)


def test_parse_and_apply_orangepi_lineout_control():
    drv = AudioDriver()
    amixer_set_out = (
        "Simple mixer control 'Lineout volume control',0\n"
        "  Capabilities: volume volume-joined\n"
        "  Playback channels: Mono\n"
        "  Limits: 0 - 31\n"
        "  Mono: 25 [81%]\n"
    )
    amixer_mute_out = (
        "Simple mixer control 'Audio lineout',0\n"
        "  Capabilities: pswitch pswitch-joined\n"
        "  Playback channels: Mono\n"
        "  Mono: Playback [on]\n"
    )
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if "Lineout volume control" in cmd:
            return SimpleNamespace(returncode=0, stdout=amixer_set_out, stderr="")
        if "Audio lineout" in cmd:
            return SimpleNamespace(returncode=0, stdout=amixer_mute_out, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="not found")

    with patch("app.audio.audio_driver.config.SIMULATION", False), \
         patch("app.audio.audio_driver.shutil.which", return_value="/usr/bin/amixer"), \
         patch("app.audio.audio_driver.subprocess.run", side_effect=fake_run):
        res = drv.set_board_alsa_volume(80, muted=False)

    assert res["applied"] is True
    assert res["control"] == "Lineout volume control"
    assert res["volume_percent"] == 81
    assert res["raw_step"] == 25
    assert res["muted"] is False
    assert any("Lineout volume control" in c and "80%" in c for c in calls)
    assert any("Audio lineout" in c and "on" in c for c in calls)


def test_api_get_and_post_board_volume():
    r_get = client.get("/api/audio/board-volume")
    assert r_get.status_code == 200
    data = r_get.json()
    assert "volume_percent" in data
    assert "muted" in data
    assert "control" in data

    r_post = client.post("/api/audio/board-volume", json={"volume_percent": 75, "muted": True})
    assert r_post.status_code == 200
    pdata = r_post.json()
    assert pdata["volume_percent"] == 75
    assert pdata["muted"] is True

    # Restore to 80% unmuted cleanly
    r_restore = client.post("/api/audio/board-volume", json={"volume_percent": 80, "muted": False})
    assert r_restore.status_code == 200
    assert r_restore.json()["volume_percent"] == 80
    assert r_restore.json()["muted"] is False
