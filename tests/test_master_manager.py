import importlib
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch
import zipfile

import pytest

from tools import master_manager_core as core


def test_env_read_write_and_generate_secret(tmp_path):
    env_file = tmp_path / ".env"
    secret = core.generate_secret(16)
    assert len(secret) == 32
    assert secret != core.generate_secret(16)

    core.write_env_file(
        env_file,
        {
            "NODE_ROLE": "master",
            "PA_API_KEY": secret,
            "ADMIN_USERNAME": "admin",
        },
    )
    loaded = core.read_env_file(env_file)
    assert loaded["NODE_ROLE"] == "master"
    assert loaded["PA_API_KEY"] == secret
    assert loaded["ADMIN_USERNAME"] == "admin"


def test_build_child_install_command():
    cmd = core.build_child_install_command(
        zone_name="อาคารอำนวยการ",
        master_host="100.64.0.10",
        node_token="tok-abc",
    )
    assert "sudo bash install_child.sh" in cmd
    assert '--zone "อาคารอำนวยการ"' in cmd
    assert '--master "100.64.0.10"' in cmd
    assert '--token "tok-abc"' in cmd
    assert '--pin "PA20"' in cmd
    assert "--ts-authkey" not in cmd

    cmd_ts = core.build_child_install_command(
        zone_name="Zone 2",
        master_host="100.64.0.10",
        node_token="tok-xyz",
        gpio_pin="PA6",
        ts_authkey="tskey-auth-123",
    )
    assert '--pin "PA6"' in cmd_ts
    assert '--ts-authkey "tskey-auth-123"' in cmd_ts

    cmd_lan = core.build_child_install_command(
        zone_name="Zone LAN",
        master_host="192.168.1.50",
        node_token="tok-lan",
        network_mode="lan",
    )
    assert '--mode "lan"' in cmd_lan
    assert "--ts-authkey" not in cmd_lan

    cmd_funnel = core.build_child_install_command(
        zone_name="Zone Remote",
        master_host="https://master.tail.ts.net",
        node_token="tok-rem",
        network_mode="funnel",
    )
    assert '--mode "funnel"' in cmd_funnel
    assert core.get_local_lan_ip() != ""


def test_migration_bundle_export_import_and_zip_slip_guard(tmp_path):
    src_dir = tmp_path / "old_master"
    (src_dir / "local_data" / "audio_cache").mkdir(parents=True)
    (src_dir / ".env").write_text("NODE_ROLE=master\nPA_API_KEY=k123\n", encoding="utf-8")
    (src_dir / "local_data" / "pa_schedule.db").write_bytes(b"SQLITE-DATA")
    (src_dir / "local_data" / "audio_cache" / "sample.wav").write_bytes(b"RIFFWAVE")

    zip_no_cache = tmp_path / "bundle_no_cache.zip"
    exp = core.export_migration_bundle(src_dir, zip_no_cache, include_audio_cache=False)
    assert exp["files_count"] == 2
    assert ".env" in exp["files"]
    assert "local_data/pa_schedule.db" in exp["files"]

    dst_dir = tmp_path / "new_master"
    dst_dir.mkdir()
    imp = core.import_migration_bundle(dst_dir, zip_no_cache)
    assert imp["files_count"] == 2
    assert (dst_dir / ".env").read_text(encoding="utf-8") == "NODE_ROLE=master\nPA_API_KEY=k123\n"
    assert (dst_dir / "local_data" / "pa_schedule.db").read_bytes() == b"SQLITE-DATA"
    assert not (dst_dir / "local_data" / "audio_cache" / "sample.wav").exists()

    zip_with_cache = tmp_path / "bundle_with_cache.zip"
    exp2 = core.export_migration_bundle(src_dir, zip_with_cache, include_audio_cache=True)
    assert exp2["files_count"] == 3
    imp2 = core.import_migration_bundle(dst_dir, zip_with_cache)
    assert imp2["files_count"] == 3
    assert (dst_dir / "local_data" / "audio_cache" / "sample.wav").read_bytes() == b"RIFFWAVE"

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwned")

    safe_dst = tmp_path / "safe_dst"
    safe_dst.mkdir()
    with pytest.raises(ValueError):
        core.import_migration_bundle(safe_dst, evil_zip)
    assert not (tmp_path / "escape.txt").exists()


def test_uninstall_master_setup_runs_cleanup_and_respects_remove_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("NODE_ROLE=master\n", encoding="utf-8")

    fake_res = MagicMock(returncode=0, stdout="", stderr="")
    with patch.object(subprocess, "run", return_value=fake_res) as mock_run:
        res_keep = core.uninstall_master_setup(tmp_path, remove_env=False)
        assert res_keep["env_removed"] is False
        assert env_file.exists()
        assert mock_run.call_count >= 2

        res_rm = core.uninstall_master_setup(tmp_path, remove_env=True)
        assert res_rm["env_removed"] is True
        assert not env_file.exists()


def test_gui_module_imports_and_launcher_bat_exists():
    mod = importlib.import_module("tools.master_manager")
    assert hasattr(mod, "create_setup_server")
    desktop_mod = importlib.import_module("tools.master_desktop_gui")
    assert hasattr(desktop_mod, "SmartVoiceDesktopSetupApp")
    bat = Path("setup/master-pc-windows/PTC_SmartVoice_Manager.bat").read_text(encoding="utf-8")
    assert "master_manager.py" in bat
    desktop_bat = Path("setup/master-pc-windows/PTC_SmartVoice_Desktop_Setup.bat").read_text(encoding="utf-8")
    assert "master_desktop_gui.py" in desktop_bat
    assert Path("static/ptc_logo.ico").is_file()


def test_local_web_setup_studio_server_routes(tmp_path):
    import json
    import threading
    import urllib.request
    from tools import master_manager as mm

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "master_manager_ui.html").write_text("<html><body>Studio</body></html>", encoding="utf-8")
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "ptc_smartvoice_logo.svg").write_text("<svg></svg>", encoding="utf-8")
    (tmp_path / "static" / "ptc_logo.png").write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
    core.write_env_file(tmp_path / ".env", {"NODE_ROLE": "master", "PA_API_KEY": "k1", "NODE_TOKEN": "t1"})

    server = mm.create_setup_server(base_dir=tmp_path, port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert core.is_master_server_running(port=port) is True

        with urllib.request.urlopen(f"{base}/", timeout=5) as r:
            assert r.status == 200
            assert "Studio" in r.read().decode("utf-8")

        with urllib.request.urlopen(f"{base}/logo.svg", timeout=5) as r:
            assert r.status == 200
            assert "<svg>" in r.read().decode("utf-8")

        with urllib.request.urlopen(f"{base}/college-logo", timeout=5) as r:
            assert r.status == 200
            assert r.headers.get("Content-Type", "").startswith("image/png")
            assert r.read().startswith(b"\x89PNG")

        with urllib.request.urlopen(f"{base}/api/setup/state", timeout=5) as r:
            state = json.loads(r.read().decode("utf-8"))
            assert state["env"]["PA_API_KEY"] == "k1"
            assert "tailscale" in state
            assert "server_running" in state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_lan_arp_scan_and_ssh_helpers_with_mock(tmp_path):
    arp_out = (
        "Interface: 192.168.1.10 --- 0x6\n"
        "  Internet Address      Physical Address      Type\n"
        "  192.168.1.1           aa-bb-cc-dd-ee-01     dynamic\n"
        "  192.168.1.214         56-ad-b5-0c-3c-3c     dynamic\n"
        "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n"
    )
    with patch.object(core, "_run_cmd", return_value={"ok": True, "returncode": 0, "stdout": arp_out, "stderr": ""}):
        hosts = core.scan_lan_arp_hosts()
        ips = [h["ip"] for h in hosts]
        assert "192.168.1.214" in ips
        assert "192.168.1.255" not in ips

    with pytest.raises(ValueError):
        core.ssh_set_child_static_ip("192.168.1.214", "root", "pw", "eth0;rm -rf /", "192.168.1.50/24", "192.168.1.1")
    with pytest.raises(ValueError):
        core.ssh_set_child_static_ip("192.168.1.214", "root", "pw", "eth0", "not-an-ip", "192.168.1.1")

    fake_client = MagicMock()
    fake_sftp = MagicMock()
    fake_client.open_sftp.return_value = fake_sftp

    with patch.object(core, "_open_ssh_client", return_value=fake_client), patch.object(
        core,
        "_ssh_exec",
        side_effect=[
            (0, "orangepipcplus", ""),
            (0, "eth0 192.168.1.214/24\nwlan0 192.168.102.96/22", ""),
            (0, "192.168.1.1 eth0", ""),
        ],
    ):
        info = core.ssh_inspect_child_network("192.168.1.214", "root", "orangepi")
        assert info["ok"] is True
        assert info["hostname"] == "orangepipcplus"
        assert info["interfaces"]["eth0"] == "192.168.1.214/24"
        assert info["gateway"] == "192.168.1.1"

    with patch.object(core, "_open_ssh_client", return_value=fake_client), patch.object(
        core, "_ssh_exec", return_value=(0, "NMCLI_OK", "")
    ):
        res_ip = core.ssh_set_child_static_ip("192.168.1.214", "root", "orangepi", "eth0", "192.168.1.220/24", "192.168.1.1")
        assert res_ip["ok"] is True
        assert res_ip["new_ip"] == "192.168.1.220"

    (tmp_path / "setup" / "child-orangepi").mkdir(parents=True)
    (tmp_path / "setup" / "child-orangepi" / "install_child.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    with patch.object(core, "_open_ssh_client", return_value=fake_client), patch.object(
        core, "_ssh_exec", return_value=(0, "PTC SmartVoice Child Node configured", "")
    ):
        res_setup = core.ssh_auto_setup_child(
            base_dir=tmp_path,
            host="192.168.1.214",
            username="root",
            password="orangepi",
            zone_name="Zone 1",
            master_host="192.168.1.10",
            node_token="tok-123",
            network_mode="lan",
        )
        assert res_setup["ok"] is True
        assert fake_sftp.put.called
