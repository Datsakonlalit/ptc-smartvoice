"""The update button of PTC Voice: the real SSH code and the real install.sh against a small pretend Pi on this PC."""

import stat
import threading
import time
from pathlib import Path

import pytest

from test_pi_link import PI_PASSWORD, ssh_pi  # noqa: F401 - fixture
from tools import master_manager_core as core
from tools import pa_bridge_worker as worker
from tools import safe_update

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def script(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def pi(ssh_pi, tmp_path, monkeypatch):  # noqa: F811
    """program = what runs on the Pi, repo = the new code on this PC."""
    program, repo, bin_dir = tmp_path / "program", tmp_path / "repo", tmp_path / "bin"
    bin_dir.mkdir()
    for base, text in ((program, "old"), (repo, "new")):
        for name in ("app/api/main.py", "app/v", "static/index.html", "static/v"):
            (base / name).parent.mkdir(parents=True, exist_ok=True)
            (base / name).write_text(text, newline="\n")
    (program / ".env").write_text("SECRET=1", newline="\n")
    (repo / "setup/update-pi").mkdir(parents=True)
    # The real installer, with the pretend system commands first (Git Bash puts its own folders in front of PATH).
    fake_path = f'PATH="{bin_dir.as_posix().replace("C:", "/c")}:$PATH"\n'.encode()
    (repo / "setup/update-pi/install.sh").write_bytes(fake_path + (ROOT / "setup/update-pi/install.sh").read_bytes())
    (tmp_path / "data").mkdir()
    for name in ("systemctl", "nmcli", "ip", "sleep", "chown", "flock", "python"):
        script(bin_dir / name, "exit 0")
    script(bin_dir / "free", "echo Mem; echo Mem")
    script(bin_dir / "df", 'printf "h\\nx 1 1 9999 1 /\\n"')
    script(bin_dir / "curl", 'grep -qv "$(cat "$BROKEN" 2>/dev/null || echo nothing)" "$APP_DIR/app/v"')
    for key, value in {"APP_DIR": program, "DATA_DIR": tmp_path / "data", "PY": bin_dir / "python", "BROKEN": tmp_path / "broken"}.items():
        monkeypatch.setenv(key, value.as_posix().replace("C:", "/c"))
    ssh_pi.base_dir, ssh_pi.program, ssh_pi.repo, ssh_pi.tmp = repo, program, repo, tmp_path
    ssh_pi.state_now = "STANDBY"

    def http(_method, _host, _port, path, body=None, timeout=5.0):
        if path == "/api/public/overview":
            return 200, {"system_state": ssh_pi.state_now}
        return 200, {"services": {"fastapi": {"status": "ok", "version": "9.9.9"}}}

    ssh_pi.http = http
    return ssh_pi


def update(pi, password=PI_PASSWORD):
    log: list[str] = []
    return safe_update.update_master(pi.repo, HOST, "root", password, on_log=log.append, pi=pi), log


def versions(pi) -> set[str]:
    return {(pi.program / part / "v").read_text().strip() for part in ("app", "static")}


def test_good_update_is_live_and_the_old_program_is_kept(pi):
    result, log = update(pi)
    assert result["ok"] and result["version"] == "9.9.9" and versions(pi) == {"new"}
    backup = next((pi.tmp / "data/backups").iterdir())
    assert (backup / "app/v").read_text().strip() == "old" and (pi.program / ".env").read_text() == "SECRET=1"
    assert any(line.startswith("[1/8]") for line in log) and "อัปเดตสำเร็จ" in log[-1]
    assert PI_PASSWORD not in "\n".join(log) and not list(pi.test_folder.iterdir())


def test_code_that_does_not_start_is_rolled_back_and_reported_as_a_failure(pi):
    (pi.tmp / "broken").write_text("new", newline="\n")
    result, _ = update(pi)
    assert result["ok"] is False and result["outcome"] == "rolled_back" and "ย้อนกลับ" in result["error"]
    assert versions(pi) == {"old"}


def test_dropped_network_does_not_stop_the_update(pi):
    restarting, cuts = pi.tmp / "restarting", []
    script(pi.tmp / "bin/systemctl", f'touch "{restarting.as_posix().replace("C:", "/c")}"; /usr/bin/sleep 4')

    def cut():
        end = time.monotonic() + 30
        while not restarting.exists() and time.monotonic() < end:
            time.sleep(0.05)
        for transport in list(pi.test_transports):
            cuts.append(transport.is_active())
            transport.close()

    threading.Thread(target=cut, daemon=True).start()
    result, _ = update(pi)
    assert any(cuts) and len(pi.test_transports) > len(cuts), "the connection was not cut and made again"
    assert result["ok"] and versions(pi) == {"new"}


def test_nothing_changes_during_an_announcement_with_a_wrong_password_or_a_second_update(pi):
    pi.state_now = "PLAYING"
    result, _ = update(pi)
    assert result["outcome"] == "announcing"
    pi.state_now = "STANDBY"
    result, _ = update(pi, "wrong-password")
    assert result["outcome"] == "bad_login" and "wrong-password" not in result["error"]
    script(pi.tmp / "bin/flock", "exit 1")
    result, _ = update(pi)
    assert result["ok"] is False and "อีกงาน" in result["error"]
    assert versions(pi) == {"old"} and not (pi.tmp / "data/backups").exists()


def test_another_machine_at_the_same_address_never_gets_the_password(pi):
    import paramiko

    pi.known.remember(pi._name(HOST), paramiko.ECDSAKey.generate())
    result, _ = update(pi)
    assert result["outcome"] == "key_changed" and "studio_known_hosts" in result["error"]
    assert not any(t.is_authenticated() for t in pi.test_transports) and versions(pi) == {"old"}


def test_button_shows_each_line_once_and_fails_when_rolled_back(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(worker, "_emit", sent.append)

    def fake(_root, host, _user, _password, port=22, on_log=None):
        on_log("[3/8] สำรองของเดิม")
        return {"ok": False, "host": host, "error": "ย้อนกลับแล้ว", "streamed": True}

    monkeypatch.setattr(safe_update, "update_master", fake)
    result = worker.handle_operation("j", "ssh_fast_sync_master", {"host": "192.168.1.50:8000", "password": "x"})
    assert result["ok"] is False and result["host"] == "192.168.1.50"
    assert [e["line"] for e in sent if e["type"] == "log"][1:] == ["[3/8] สำรองของเดิม"]
    assert [e["pct"] for e in sent if e["type"] == "progress"] == [37]


def test_protected_machine_is_refused_before_any_connection(monkeypatch):
    monkeypatch.setattr(safe_update, "update_master", lambda *a, **k: pytest.fail("must not be called"))
    with pytest.raises(ValueError):
        core.ssh_fast_sync_master("192.168.100.254", "root", "x", ROOT)
    with pytest.raises(PermissionError):
        worker.handle_operation("j", "ssh_fast_sync_master", {"host": "192.168.100.254:8000"})
