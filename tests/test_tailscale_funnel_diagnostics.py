"""TDD Suite for Tailscale Funnel Truthful Status & Enable-URL Detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from tools import master_manager_core as core

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_ssh_check_master_health_does_not_report_fake_funnel_url_when_funnel_inactive(monkeypatch) -> None:
    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    # Simulate board where Tailscale is Running with DNSName, but `tailscale funnel status` is 'No serve config'
    monkeypatch.setattr(
        core,
        "_ssh_exec",
        lambda client, cmd, timeout=20.0: (
            0,
            "SVC_MASTER=active\n"
            "SVC_TAILSCALE=active\n"
            "SVC_WATCHDOG=active\n"
            "SVC_ZRAM=active\n"
            "RAM_AVAIL_MB=250\n"
            "ZRAM_FREE_MB=200\n"
            "HEALTH_OK=1\n"
            "TS_DNS=ptc-master-2.example.ts.net\n"
            "FUNNEL_ACTIVE=0\n"
            "FUNNEL_URL=\n",
            "",
        ),
    )
    h = core.ssh_check_master_health("192.168.102.98", "root", "0000")
    assert h["ok"] is True
    assert h["funnel_active"] is False
    assert h["funnel_url"] == "", f"Must not report fake funnel_url when FUNNEL_ACTIVE=0: {h}"
    assert h["tailscale_dns"] == "ptc-master-2.example.ts.net"


def test_ssh_enable_tailscale_funnel_captures_funnel_enable_url_and_honest_status(monkeypatch) -> None:
    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    captured_cmds: list[str] = []

    def _fake_exec(_client, cmd: str, timeout: float = 45.0):
        captured_cmds.append(cmd)
        return (
            0,
            "AUTH_URL=\n"
            "FUNNEL_ENABLE_URL=https://login.tailscale.com/f/funnel?node=nzPvazWGaR11CNTRL\n"
            "FUNNEL_ACTIVE=0\n"
            "TS_DNS=ptc-master-2.example.ts.net\n"
            "FUNNEL_URL=\n",
            "",
        )

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec)
    res = core.ssh_enable_tailscale_funnel("192.168.102.98", "root", "0000", hostname="ptc-master-2")
    # Command MUST NOT swallow funnel output with >/dev/null and MUST bound with timeout
    assert "timeout " in captured_cmds[0] and "funnel --bg 8000" in captured_cmds[0]
    assert "funnel --bg 8000 >/dev/null" not in captured_cmds[0]
    assert res["funnel_enable_url"] == "https://login.tailscale.com/f/funnel?node=nzPvazWGaR11CNTRL"
    assert res["funnel_active"] is False
    assert res["funnel_url"] == ""
    assert res["ok"] is True  # Actionable URL returned so UI can open approval page


def test_ssh_poll_tailscale_and_funnel_verifies_funnel_active_or_returns_enable_url(monkeypatch) -> None:
    fake_client = MagicMock()
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **kw: fake_client)

    calls = {"n": 0}

    def _fake_exec(_client, cmd: str, timeout: float = 20.0):
        calls["n"] += 1
        if "tailscale status --json" in cmd:
            return (0, "STATE=Running\nDNS=ptc-master-2.example.ts.net\n", "")
        if "tailscale funnel" in cmd:
            return (
                0,
                "FUNNEL_ENABLE_URL=https://login.tailscale.com/f/funnel?node=nzPvazWGaR11CNTRL\n"
                "FUNNEL_ACTIVE=0\n",
                "",
            )
        return (0, "", "")

    monkeypatch.setattr(core, "_ssh_exec", _fake_exec)
    res = core.ssh_poll_tailscale_and_funnel("192.168.102.98", "root", "0000", hostname="ptc-master-2", wait_seconds=5)
    assert res["ok"] is False, "Must NOT claim ok=True when Funnel is still not enabled on tailnet!"
    assert res["funnel_active"] is False
    assert res["funnel_enable_url"] == "https://login.tailscale.com/f/funnel?node=nzPvazWGaR11CNTRL"
    assert res["funnel_url"] == ""


def test_desktop_ui_handles_funnel_enable_url_and_diagnose_checks_funnel() -> None:
    html = (ROOT_DIR / "desktop-rust" / "dist" / "index.html").read_text(encoding="utf-8")
    assert "funnel_enable_url" in html, "Desktop UI must open data.funnel_enable_url when Funnel needs tailnet approval!"

    core_src = (ROOT_DIR / "tools" / "master_manager_core.py").read_text(encoding="utf-8")
    diag_idx = core_src.find("def ssh_diagnose_and_heal")
    diag_block = core_src[diag_idx : diag_idx + 6000]
    assert "funnel status" in diag_block, "ssh_diagnose_and_heal must verify actual `tailscale funnel status`!"
    assert "timeout " in diag_block and "tailscale funnel --bg 8000" in diag_block, (
        "Auto-heal must wrap `tailscale funnel --bg 8000` with timeout so it cannot hang!"
    )
