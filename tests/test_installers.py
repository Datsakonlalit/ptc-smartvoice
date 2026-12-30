from pathlib import Path


def test_setup_scripts_contain_required_guards():
    setup_master = Path("scripts/setup_master.ps1").read_text(encoding="utf-8")
    assert "NODE_ROLE=master" in setup_master
    assert "PA_API_KEY" in setup_master
    assert "NODE_TOKEN" in setup_master
    assert "SESSION_SECRET" in setup_master
    assert "ADMIN_USERNAME" in setup_master
    assert "ADMIN_PASSWORD" in setup_master
    assert "tailscale funnel --bg 8000" in setup_master

    setup_child = Path("scripts/setup_child.sh").read_text(encoding="utf-8")
    assert "--zone" in setup_child
    assert "--master" in setup_child
    assert "--token" in setup_child
    assert "--pin" in setup_child
    assert "PA20" in setup_child
    assert "wifi.powersave = 2" in setup_child
    assert "tailscale" in setup_child
    assert "/etc/ptc-smartvoice-child.env" in setup_child
    assert "NODE_ROLE=child" in setup_child
    assert "Restart=always" in setup_child
    assert "StartLimitIntervalSec=0" in setup_child
    assert "Asia/Bangkok" in setup_child
    assert "hwclock" in setup_child
    assert "ptc-smartvoice-time" in setup_child
    assert "https://www.google.com" in setup_child


def test_setup_packaging_and_sync():
    install_bat = Path("setup/master-pc-windows/install_master.bat").read_text(encoding="utf-8")
    start_bat = Path("setup/master-pc-windows/start_master.bat").read_text(encoding="utf-8")
    master_readme = Path("setup/master-pc-windows/README.md").read_text(encoding="utf-8")
    setup_master = Path("scripts/setup_master.ps1").read_text(encoding="utf-8")
    assert "setup_master.ps1" in install_bat
    assert "uvicorn app.api.main:app" in start_bat
    assert "goto " in start_bat.lower()
    assert "Register-ScheduledTask" in setup_master or "schtasks" in setup_master
    assert "install_master.bat" in master_readme

    child_sh = Path("setup/child-orangepi/install_child.sh").read_text(encoding="utf-8")
    child_readme = Path("setup/child-orangepi/README.md").read_text(encoding="utf-8")
    assert child_sh == Path("scripts/setup_child.sh").read_text(encoding="utf-8")
    assert "StartLimitIntervalSec=0" in child_sh
    assert "Restart=always" in child_sh
    assert "wifi.powersave = 2" in child_sh
    assert "install_child.sh" in child_readme
