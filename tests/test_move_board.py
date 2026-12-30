"""Moving to a new Pi: the backup is usable, a failed restore puts the old data back, and nothing claims a false success."""

import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tools import master_manager_core as core

ROOT = Path(__file__).resolve().parents[1]
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(GIT_BASH) if GIT_BASH.is_file() else shutil.which("bash")


def make_db(path: Path, title: str) -> Path:
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE schedules (title TEXT)")
    db.execute("INSERT INTO schedules VALUES (?)", (title,))
    db.commit()
    db.close()
    return path


def title_in(path: Path) -> str:
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT title FROM schedules").fetchone()[0]
    finally:
        db.close()


def make_backup(folder: Path) -> Path:
    out = folder / "backup.zip"
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr(".env", "NODE_TOKEN=old-board\nCODE_EDIT_PASSWORD_HASH='x'\n")
        zf.write(make_db(folder / "old.db", "old board"), "pa_schedule.db")
        zf.writestr("audio_presets/bell.mp3", b"sound")
    return out


def run_restore(tmp_path: Path, *, answers: str, installed: bool = True) -> tuple[subprocess.CompletedProcess, Path]:
    """`answers` is a shell test that says when the web page of the pretend Pi answers."""
    app, data, bin_dir = tmp_path / "app", tmp_path / "data", tmp_path / "bin"
    for folder in (app / "app/api", data, bin_dir):
        folder.mkdir(parents=True)
    if installed:
        (app / "app/api/main.py").write_text("")
    (app / ".env").write_text("NODE_TOKEN=new-board\n")
    make_db(data / "pa_schedule.db", "new board")
    for name, body in {"systemctl": "exit 0", "sleep": "exit 0", "curl": answers}.items():
        (bin_dir / name).write_text(f"#!/bin/bash\n{body}\n", newline="\n")
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ, "APP_DIR": app.as_posix(), "DATA_DIR": data.as_posix(), "ZIP": make_backup(tmp_path).as_posix(),
        "PY": Path(sys.executable).as_posix(), "HEALTH_TRIES": "2", "GUARD_DIR": "/none", "FAKE_BIN": bin_dir.as_posix(),
    }
    script = (ROOT / "setup/move-board/restore.sh").read_text(encoding="utf-8")
    fake_first = 'PATH="$(cygpath -u "$FAKE_BIN" 2>/dev/null || echo "$FAKE_BIN"):$PATH"\n'
    done = subprocess.run([BASH, "-c", fake_first + script], env=env, capture_output=True, text=True, timeout=60, check=False)
    return done, tmp_path


@pytest.mark.skipif(not BASH, reason="no bash")
def test_restore_brings_the_old_board_over(tmp_path):
    done, base = run_restore(tmp_path, answers="exit 0")
    assert done.stdout.strip().endswith("RESTORE_OK"), done.stderr
    assert title_in(base / "data/pa_schedule.db") == "old board"
    assert (base / "app/.env").read_text() == "NODE_TOKEN=old-board\n"  # the code page stays off without its watcher
    assert (base / "app/audio_presets/bell.mp3").read_bytes() == b"sound"
    kept = next((base / "data/backups").iterdir())
    assert title_in(kept / "pa_schedule.db") == "new board"
    assert not (base / "backup.zip").exists()  # it holds passwords


@pytest.mark.skipif(not BASH, reason="no bash")
def test_restore_that_does_not_start_puts_the_data_back(tmp_path):
    done, base = run_restore(tmp_path, answers='grep -q new-board "$APP_DIR/.env"')
    assert done.returncode != 0 and "RESTORE_UNDONE" in done.stdout, done.stderr
    assert title_in(base / "data/pa_schedule.db") == "new board"
    assert "new-board" in (base / "app/.env").read_text()


@pytest.mark.skipif(not BASH, reason="no bash")
def test_restore_refuses_a_pi_without_the_system(tmp_path):
    done, base = run_restore(tmp_path, answers="exit 0", installed=False)
    assert done.returncode != 0 and "NOT_INSTALLED" in done.stdout
    assert title_in(base / "data/pa_schedule.db") == "new board"


def test_a_file_that_is_not_a_board_backup_is_refused_before_touching_the_pi(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "_open_ssh_client", MagicMock(side_effect=AssertionError("touched the Pi")))
    wrong = tmp_path / "photos.zip"
    with zipfile.ZipFile(wrong, "w") as zf:
        zf.writestr("a.jpg", b"x")
    with pytest.raises(ValueError, match="ยังไม่ได้เปลี่ยนอะไร"):
        core.ssh_restore_master_bundle("192.168.1.50", "root", "pw", wrong)


def test_a_broken_backup_does_not_replace_the_older_good_one(tmp_path, monkeypatch):
    client = MagicMock()
    client.open_sftp.return_value.get.side_effect = lambda _remote, local: Path(local).write_bytes(b"cut off")
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **k: client)
    monkeypatch.setattr(core, "_ssh_exec", lambda *a, **k: (0, "BACKUP_OK", ""))
    good = make_backup(tmp_path)
    before = good.read_bytes()
    result = core.ssh_backup_master_bundle("192.168.1.50", "root", "pw", good)
    assert not result["ok"] and "ใช้ไม่ได้" in result["error"]
    assert good.read_bytes() == before and not list(tmp_path.glob("*.part"))


def test_first_password_change_is_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "_open_ssh_client", lambda *a, **k: MagicMock())
    monkeypatch.setattr(core, "_ssh_exec", lambda *a, **k: (1, "", "Password change required but no TTY available."))
    assert "เปลี่ยนรหัสครั้งแรก" in core.ssh_backup_master_bundle("192.168.1.50", "root", "pw", tmp_path / "b.zip")["error"]


@pytest.mark.skipif(not BASH, reason="no bash")
@pytest.mark.parametrize("failing", ["curl", "tailscale"])
def test_installation_succeeds_when_only_tailscale_fails(tmp_path, failing):
    text = (ROOT / "setup/master-orangepi-lite/install_master_lite.sh").read_text(encoding="utf-8")
    step = text[text.index('echo "[5/5]'):]
    fakes = "curl() { return 6; }\n" if failing == "curl" else "tailscale() { return 1; }\nsystemctl() { return 1; }\ntimeout() { return 1; }\n"
    script = f'set -euo pipefail\nAPP_DIR=/none TS_AUTHKEY=k TS_HOSTNAME=t PY_BIN=true\nPATH=/usr/bin:/bin\n{fakes}{step}'
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0 and "MASTER_LITE_OK" in done.stdout, done.stderr
