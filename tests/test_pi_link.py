"""The way to a Pi (tools/pi_link): real SSH to a small server on this PC, trusted machines, and no passwords in sight."""

import hashlib
import io
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import paramiko
import pytest

from tools.pi_link.common import StateStore, StudioError, check_host, parse_master
from tools.pi_link.jobs import Job
from tools.pi_link.pi_ssh import KnownHosts, PiSession, PiSsh, fingerprint, hash_code_password, make_package, open_link

ROOT = Path(__file__).resolve().parents[1]
PI_PASSWORD = "pi-Secret-9"


def new_job():
    return Job("test", "test")


# --- addresses ---


@pytest.mark.parametrize("address", ["192.168.100.254", "http://192.168.100.254:8000/x", " 192.168.100.254 ", "192.168.64766", "0xC0A8FCFE"])
def test_protected_machine_is_refused_everywhere(tmp_path, address):
    pi = PiSsh(ROOT, StateStore(None), tmp_path / "hosts", connect=lambda *a: pytest.fail("must not connect"))
    for call in (lambda: check_host(address), lambda: parse_master(address), lambda: pi.check_key(address), lambda: pi.login(address, "root", "x")):
        with pytest.raises(StudioError) as caught:
            call()
        # Windows does not understand the odd spellings at all, which also ends in a refusal
        assert caught.value.code == "protected" if "252.254" in address else caught.value.code in ("protected", "bad_address")


def test_protected_machine_behind_a_name(monkeypatch):
    monkeypatch.setattr(socket, "gethostbyname", lambda name: "192.168.100.254")
    with pytest.raises(StudioError) as caught:
        check_host("innocent.local")
    assert caught.value.code == "protected"


def test_master_address_forms():
    assert parse_master("http://10.0.0.5/") == ("10.0.0.5", 8000)
    assert parse_master("10.0.0.5:8080") == ("10.0.0.5", 8080)
    assert parse_master("https://10.0.0.5") == ("10.0.0.5", 443)


def test_known_hosts_file_survives_a_restart(tmp_path):
    path, key = tmp_path / "hosts", paramiko.ECDSAKey.generate()
    KnownHosts(path).remember("10.0.0.5", key)
    KnownHosts(path).remember("10.0.0.6", key)
    KnownHosts(path).forget("10.0.0.6")
    assert KnownHosts(path).of("10.0.0.5")[0] == key and not KnownHosts(path).of("10.0.0.6")


def test_code_page_hash_is_accepted_by_the_code_page():
    stored = hash_code_password("correct horse 1")
    _, rounds, salt, digest = stored.split("$")
    assert int(rounds) >= 200_000
    assert hashlib.pbkdf2_hmac("sha256", b"correct horse 1", salt.encode(), int(rounds)).hex() == digest
    access = pytest.importorskip("app.codeedit.access")
    assert access.password_matches("correct horse 1", stored) and not access.password_matches("other", stored)


def test_package_has_no_secrets_or_caches(tmp_path):
    (tmp_path / "app/__pycache__").mkdir(parents=True)
    for name, data in {"app/a.py": b"1", "app/.env": b"X=1", "app/__pycache__/a.pyc": b"0", "run.sh": b"a\r\nb\r\n"}.items():
        (tmp_path / name).write_bytes(data)
    with tarfile.open(fileobj=io.BytesIO(make_package({"app": tmp_path / "app", "run.sh": tmp_path / "run.sh"}))) as tar:
        assert tar.getnames() == ["app/a.py", "run.sh"]
        assert tar.extractfile("run.sh").read() == b"a\nb\n"


# --- Pi over a real SSH connection to a small server on this PC, running the real shell commands ---

BASH = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"


class LoopbackServer(paramiko.ServerInterface):
    def __init__(self, folder):
        self.folder, self.ready = folder, threading.Event()

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if password == PI_PASSWORD else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        threading.Thread(target=self._run, args=(channel, command.decode()), daemon=True).start()
        return True

    def _run(self, channel, command):
        stdin = b""
        while chunk := channel.recv(65536):
            stdin += chunk
        here = self.folder.as_posix().replace("C:", "/c")
        script = 'command -v setsid >/dev/null || setsid() { "$@"; }\n' + command.replace("/var/tmp", here)
        done = subprocess.run([BASH, "-c", script], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
        channel.sendall(done.stdout.replace(here.encode(), b"/var/tmp"))
        channel.send_exit_status(done.returncode)
        channel.close()


@pytest.fixture
def ssh_pi(tmp_path):
    if not BASH or not Path(BASH).is_file():
        pytest.skip("needs bash")
    folder, key = tmp_path / "remote", paramiko.ECDSAKey.generate()
    folder.mkdir()
    listener = socket.create_server(("127.0.0.1", 0))
    transports = []

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            transport = paramiko.Transport(connection)
            transport.add_server_key(key)
            transport.start_server(threading.Event(), LoopbackServer(folder))  # an event: do not wait here
            transports.append(transport)

    threading.Thread(target=serve, daemon=True).start()
    pi = PiSsh(ROOT, StateStore(None), tmp_path / "hosts", port=listener.getsockname()[1], connect=open_link)
    pi.test_folder, pi.test_transports, pi.test_key = folder, transports, key
    yield pi
    pi.close()
    listener.close()
    for transport in transports:
        transport.close()


def test_real_ssh_login_and_detached_script_survives_a_dropped_connection(ssh_pi):
    shown = ssh_pi.check_key("127.0.0.1")
    assert shown["status"] == "new" and shown["fingerprint"] == fingerprint(ssh_pi.test_key)
    with pytest.raises(StudioError) as caught:
        ssh_pi.login("127.0.0.1", "root", "wrong-password", shown["fingerprint"])
    assert caught.value.code == "bad_login" and "wrong-password" not in str(caught.value.as_dict())
    session = ssh_pi.session(ssh_pi.login("127.0.0.1", "root", PI_PASSWORD, shown["fingerprint"])["session"])
    assert ssh_pi.check_key("127.0.0.1")["status"] == "known"
    job = new_job()

    def cut():
        while not any("สอง" in line for line in job.snapshot()["log"]):
            time.sleep(0.05)
        for transport in ssh_pi.test_transports:
            transport.close()

    threading.Thread(target=cut, daemon=True).start()
    run = "echo '== หนึ่ง'; cat data; echo '== สอง'; sleep 3; echo '== สาม'; printf 'ไม่มีบรรทัดใหม่'; exit 7\n".encode()
    code, lines = ssh_pi._script(job, session, {"run.sh": run, "data": "ข้อมูล\n".encode()}, re.compile(r"== (?P<label>.+)(?P<id>)"))
    assert code == 7 and lines == ["== หนึ่ง", "ข้อมูล", "== สอง", "== สาม", "ไม่มีบรรทัดใหม่"]
    assert len(ssh_pi.test_transports) >= 5 and not list(ssh_pi.test_folder.iterdir())


def test_real_ssh_changed_key_is_refused(ssh_pi):
    ssh_pi.known.remember(ssh_pi._name("127.0.0.1"), paramiko.ECDSAKey.generate())
    for call in (lambda: ssh_pi.check_key("127.0.0.1"), lambda: ssh_pi.login("127.0.0.1", "root", PI_PASSWORD, fingerprint(ssh_pi.test_key))):
        with pytest.raises(StudioError) as caught:
            call()
        assert caught.value.code == "key_changed"
    assert not any(t.is_authenticated() for t in ssh_pi.test_transports)


def test_real_ssh_unknown_machine_never_sees_the_password(ssh_pi):
    ssh_pi.check_key("127.0.0.1")
    with pytest.raises(StudioError) as caught:
        ssh_pi.login("127.0.0.1", "root", PI_PASSWORD, "SHA256:other")
    assert caught.value.code == "key_new" and not any(t.is_authenticated() for t in ssh_pi.test_transports)


def test_sudo_user_password_goes_through_stdin_only():
    calls = []
    link = type("Link", (), {"run": lambda self, *a: (calls.append(a), (0, b""))[1]})()
    pi = PiSsh(ROOT, StateStore(None), None)
    pi._exec(PiSession("10.0.0.5", "pi", PI_PASSWORD, link, sudo="password"), "chpasswd", b"data")
    assert calls[0][:2] == ("sudo -k -S -p '' bash -c chpasswd", PI_PASSWORD.encode() + b"\ndata")


def test_code_page_is_turned_on_without_showing_its_password(ssh_pi, monkeypatch, capsys):
    from tools import code_page_on

    sent = {}
    monkeypatch.setattr(ssh_pi, "_script", lambda job, session, package, *a: (sent.update(package), (0, ["CODE_EDIT_ON"]))[1])
    monkeypatch.setattr(ssh_pi, "_web_check", lambda job, session: {"ok": True})
    with pytest.raises(StudioError):
        code_page_on.turn_on(ssh_pi, "127.0.0.1", PI_PASSWORD, "short")
    assert code_page_on.turn_on(ssh_pi, "127.0.0.1", PI_PASSWORD, "long-enough-1") == "http://127.0.0.1:8000/code"
    from app.codeedit.access import password_matches
    assert password_matches("long-enough-1", sent["secret"].decode().strip())
    assert (sent["code-guard"] / "enable.sh").is_file() and not any(p in capsys.readouterr().out for p in (PI_PASSWORD, "long-enough-1"))


def test_host_keys_are_never_accepted_blindly():
    for path in (ROOT / "tools" / "pi_link").glob("*.py"):
        assert "AutoAddPolicy" not in path.read_text(encoding="utf-8")
