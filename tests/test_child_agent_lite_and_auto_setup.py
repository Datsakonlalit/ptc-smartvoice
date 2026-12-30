import ast
import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent


def _assert_py35_compatible(source: str) -> None:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            raise AssertionError("f-string is not supported in Python 3.5")
        if hasattr(ast, "NamedExpr") and isinstance(node, ast.NamedExpr):
            raise AssertionError("walrus operator is not supported in Python 3.5")
        if isinstance(node, ast.AnnAssign):
            raise AssertionError("PEP 526 variable annotations are not supported in Python 3.5")


def test_child_agent_lite_is_py35_compatible_and_stdlib_only():
    agent_path = ROOT_DIR / "app" / "services" / "child_agent_lite.py"
    assert agent_path.is_file(), "child_agent_lite.py must exist"
    source = agent_path.read_text(encoding="utf-8")
    _assert_py35_compatible(source)

    tree = ast.parse(source)
    forbidden_third_party = {"httpx", "websockets", "fastapi", "pydantic", "uvicorn", "paramiko"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_third_party
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_third_party


def test_child_agent_lite_ws_frame_roundtrip_and_commands(tmp_path):
    from app.services import child_agent_lite as lite

    # WebSocket client frame encoding (must be masked per RFC 6455)
    raw = lite._encode_ws_frame(0x1, b'{"event":"register"}', mask=True)
    assert raw[0] == 0x81
    assert (raw[1] & 0x80) == 0x80

    # Audio cache + SHA256 verification + command handling
    wav_bytes = b"RIFF" + b"\x00" * 64
    sha = hashlib.sha256(wav_bytes).hexdigest()

    relay_calls = []
    audio_calls = []

    class FakeRelay:
        def __init__(self):
            self.state = False

        def turn_on(self):
            self.state = True
            relay_calls.append("on")

        def turn_off(self):
            self.state = False
            relay_calls.append("off")

        def is_on(self):
            return self.state

    class FakeAudio:
        def play_wav(self, path):
            audio_calls.append(("play", path))

        def stop_immediately(self):
            audio_calls.append(("stop", None))

    agent = lite.ChildAgentLite(
        node_id="zone-test",
        node_name="Zone Test",
        master_ws_url="ws://192.168.102.97:8000/ws/node/zone-test",
        node_token="tok123",
        gpio_pin="PA20",
        cache_dir=str(tmp_path),
        relay=FakeRelay(),
        audio=FakeAudio(),
        downloader=lambda url, headers: wav_bytes,
    )

    reg = agent.build_register_payload()
    assert reg["event"] == "register"
    assert reg["node_id"] == "zone-test"

    assert agent.handle_command({"cmd": "prepare", "epoch": 1, "sha256": sha, "prewarm": True}) is True
    assert relay_calls == ["on"]
    assert (tmp_path / (sha + ".wav")).is_file()

    assert agent.handle_command({"cmd": "relay_manual", "state": 0}) is True
    assert relay_calls[-1] == "off"

    assert agent.handle_command({"cmd": "emergency_stop", "epoch": 5}) is True
    assert agent.last_emergency_epoch == 5
    assert ("stop", None) in audio_calls
    assert agent.state == "STANDBY"

    # Stale epoch after emergency_stop must be rejected
    assert agent.handle_command({"cmd": "play_now", "epoch": 4, "sha256": sha}) is False


def test_ssh_auto_setup_child_uploads_lite_agent_and_installer():
    from tools import master_manager_core as core

    uploaded = []
    executed = []

    fake_sftp = MagicMock()
    fake_sftp.put.side_effect = lambda local, remote: uploaded.append((Path(local).name, remote))

    fake_client = MagicMock()
    fake_client.open_sftp.return_value = fake_sftp

    def fake_exec(client, cmd, timeout=60.0):
        executed.append(cmd)
        return (0, "PTC SmartVoice Child Node configured", "")

    with patch.object(core, "_open_ssh_client", return_value=fake_client), patch.object(
        core, "_ssh_exec", side_effect=fake_exec
    ):
        res = core.ssh_auto_setup_child(
            base_dir=ROOT_DIR,
            host="192.168.102.96",
            username="root",
            password="0000",
            zone_name="Zone Test",
            master_host="192.168.102.97",
            node_token="secret-token",
            gpio_pin="PA20",
            network_mode="lan",
        )

    assert res["ok"] is True
    uploaded_names = [name for name, _ in uploaded]
    assert "install_child.sh" in uploaded_names or "setup_child.sh" in uploaded_names
    assert "child_agent_lite.py" in uploaded_names
    assert any("--mode lan" in c or "--mode 'lan'" in c for c in executed)


def test_ssh_cleanup_child_and_clean_old_flag():
    from tools import master_manager_core as core

    executed = []
    fake_sftp = MagicMock()
    fake_client = MagicMock()
    fake_client.open_sftp.return_value = fake_sftp

    def fake_exec(client, cmd, timeout=60.0):
        executed.append(cmd)
        return (0, "CLEANUP_OK", "")

    with patch.object(core, "_open_ssh_client", return_value=fake_client), patch.object(
        core, "_ssh_exec", side_effect=fake_exec
    ):
        clean_res = core.ssh_cleanup_child(host="192.168.102.96", username="root", password="0000")
        assert clean_res["ok"] is True
        assert any("ptc-smartvoice-child" in c and "/opt/orangepi-pa" in c for c in executed)

        executed.clear()
        setup_res = core.ssh_auto_setup_child(
            base_dir=ROOT_DIR,
            host="192.168.102.96",
            username="root",
            password="0000",
            zone_name="Zone Test",
            master_host="192.168.102.97",
            node_token="tok",
            clean_old=True,
        )
        assert setup_res["ok"] is True
        assert any("rm -rf /opt/orangepi-pa" in c for c in executed)


def test_desktop_setup_bat_checks_python_and_launches_gui():
    bat_path = ROOT_DIR / "setup" / "master-pc-windows" / "PTC_SmartVoice_Desktop_Setup.bat"
    content = bat_path.read_text(encoding="utf-8")
    assert "where python" in content.lower()
    assert "master_desktop_gui.py" in content



def test_cleanup_never_deletes_a_master(tmp_path):
    """The command itself is run by a real shell on a pretend board, with its folders moved into tmp_path."""
    import shutil
    import subprocess

    import pytest

    from tools import master_manager_core as core

    shell = shutil.which("bash")
    if not shell:
        pytest.skip("needs a shell")
    sent = []
    with patch.object(core, "_open_ssh_client", return_value=MagicMock()), patch.object(
        core, "_ssh_exec", side_effect=lambda client, cmd, timeout=0: sent.append(cmd) or (3, "IS_MASTER", "")
    ):
        result = core.ssh_cleanup_child(host="192.168.102.96", username="root", password="x")
    assert result["ok"] is False and "บอร์ดแม่" in result["stderr"]
    board = tmp_path / "opt" / "orangepi-pa"
    (board / "app" / "api").mkdir(parents=True)
    (board / "app" / "api" / "main.py").write_text("x")
    here = sent[0].replace("systemctl", "true").replace("pkill", "true")
    for folder in ("/opt/", "/etc/", "/var/", "/tmp/"):
        here = here.replace(folder, "." + folder)
    done = subprocess.run([shell, "-c", here], cwd=tmp_path, capture_output=True, text=True)
    assert "IS_MASTER" in done.stdout and (board / "app" / "api" / "main.py").is_file()
    (board / "app" / "api" / "main.py").unlink()
    done = subprocess.run([shell, "-c", here], cwd=tmp_path, capture_output=True, text=True)
    assert "CLEANUP_OK" in done.stdout and not board.exists()
