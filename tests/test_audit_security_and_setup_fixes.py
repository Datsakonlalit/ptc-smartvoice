from pathlib import Path
import shutil
import subprocess

import pytest
from starlette.requests import Request

from app.api import security

ROOT = Path(__file__).resolve().parent.parent
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
BASH_BIN = shutil.which("bash") or (str(GIT_BASH) if GIT_BASH.is_file() else None)


def _make_request(client_host: str = "127.0.0.1", headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/init",
        "headers": raw_headers,
        "client": (client_host, 12345),
        "scheme": "http",
        "server": ("127.0.0.1", 8000),
    }
    return Request(scope)


@pytest.mark.parametrize(
    "header_name,header_val",
    [
        ("Tailscale-Funnel-Request", "?1"),
        ("Forwarded", "for=203.0.113.10;proto=https"),
        ("X-Forwarded-For", "203.0.113.10"),
        ("CF-Connecting-IP", "203.0.113.10"),
        ("X-Real-IP", "203.0.113.10"),
    ],
)
def test_is_trusted_local_request_rejects_proxy_headers(header_name, header_val):
    req = _make_request(client_host="127.0.0.1", headers={header_name: header_val})
    assert security.is_trusted_local_request(req) is False


def test_is_trusted_local_request_allows_direct_loopback():
    req = _make_request(client_host="127.0.0.1")
    assert security.is_trusted_local_request(req) is True


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
def test_install_master_lite_redacts_secrets_on_stdout(tmp_path):
    script_path = ROOT / "setup/master-orangepi-lite/install_master_lite.sh"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ADMIN_USERNAME=admin\n"
        "ADMIN_PASSWORD=SuperSecretPass123\n"
        "PA_API_KEY=SecretApiKey987\n"
        "NODE_TOKEN=SecretNodeTok654\n",
        encoding="utf-8",
    )
    lines = script_path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if 'PTC SmartVoice Master Credentials' in l)
    end = next(i for i in range(start, len(lines)) if lines[i] == "fi")
    snippet = "\n".join([f'APP_DIR="{tmp_path.as_posix()}"', 'if [[ -f "${APP_DIR}/.env" ]]; then', *lines[start : end + 1]])

    res = subprocess.run(
        [BASH_BIN, "-lc", snippet],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "SuperSecretPass123" not in res.stdout
    assert "SecretApiKey987" not in res.stdout
    assert "SecretNodeTok654" not in res.stdout
    assert "ADMIN_USERNAME=admin" in res.stdout


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
@pytest.mark.parametrize(
    "sh_rel",
    [
        "setup/master-orangepi-lite/install_master_lite.sh",
        "setup/child-orangepi/install_child.sh",
        "scripts/setup_child.sh",
    ],
)
def test_installer_shell_syntax_valid(sh_rel):
    res = subprocess.run(
        [BASH_BIN, "-n", str(ROOT / sh_rel)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
@pytest.mark.parametrize(
    "sh_rel",
    [
        "setup/master-orangepi-lite/install_master_lite.sh",
        "setup/child-orangepi/install_child.sh",
        "scripts/setup_child.sh",
    ],
)
def test_installer_exec_stop_post_passes_off_to_gpio_ctrl(tmp_path, sh_rel):
    lines = (ROOT / sh_rel).read_text(encoding="utf-8").splitlines()
    exec_line = next(l for l in lines if l.startswith("ExecStopPost="))
    cmd = exec_line.split("=", 1)[1].replace(r"\${RELAY_GPIO_PIN:-}", "${RELAY_GPIO_PIN:-}").replace(r"\${RELAY_GPIO_PIN}", "${RELAY_GPIO_PIN}")

    marker = tmp_path / "called.txt"
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "gpio-ctrl"
    stub.write_text(
        f'#!/usr/bin/env bash\nprintf "%s %s\\n" "$1" "$2" > "{marker.as_posix()}"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    res = subprocess.run(
        [BASH_BIN, "-lc", f'cd "{stub_dir.as_posix()}" && export PATH="$PWD:$PATH" && export RELAY_GPIO_PIN=PA20 && {cmd}'],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert marker.is_file(), f"gpio-ctrl was not called by {sh_rel}"
    assert marker.read_text(encoding="utf-8").strip() == "PA20 off"


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
@pytest.mark.parametrize("sh_rel", ["setup/child-orangepi/install_child.sh", "scripts/setup_child.sh"])
def test_installer_curl_uses_timeouts(tmp_path, sh_rel):
    lines = (ROOT / sh_rel).read_text(encoding="utf-8").splitlines()
    curl_line = next(l for l in lines if l.startswith("HTTP_DATE="))
    marker = tmp_path / "curl_args.txt"
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "curl"
    stub.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "{marker.as_posix()}"\nprintf "Date: Mon, 21 Dec 2026 00:00:00 GMT\\r\\n"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    res = subprocess.run(
        [BASH_BIN, "-lc", f'cd "{stub_dir.as_posix()}" && export PATH="$PWD:$PATH" && {curl_line} && printf "PARSED=%s\\n" "$HTTP_DATE"'],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    args = marker.read_text(encoding="utf-8")
    assert "--connect-timeout 5" in args
    assert "--max-time 10" in args
    assert "PARSED=Mon, 21 Dec 2026 00:00:00 GMT" in res.stdout


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
@pytest.mark.parametrize("sh_rel", ["setup/child-orangepi/install_child.sh", "scripts/setup_child.sh"])
@pytest.mark.parametrize("visudo_rc", [0, 1])
def test_installer_sudoers_validates_with_visudo_before_mv(tmp_path, sh_rel, visudo_rc):
    lines = (ROOT / sh_rel).read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith('SVC_USER='))
    end = next(i for i in range(start, len(lines)) if "ptc-smartvoice-time" in lines[i] and (lines[i].startswith("mv ") or lines[i].startswith("chmod ")))
    block = "\n".join(lines[start : end + 1])
    sudoers_dir = tmp_path / "sudoers.d"
    sudoers_dir.mkdir()
    block = block.replace("/etc/sudoers.d/ptc-smartvoice-time", f"{sudoers_dir.as_posix()}/ptc-smartvoice-time")
    block = block.replace("/tmp/ptc-sudoers-XXXXXX", f"{tmp_path.as_posix()}/ptc-sudoers-XXXXXX")

    log_file = tmp_path / "visudo.log"
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "visudo"
    stub.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "{log_file.as_posix()}"\nexit {visudo_rc}\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    res = subprocess.run(
        [BASH_BIN, "-lc", f'cd "{stub_dir.as_posix()}" && export PATH="$PWD:$PATH" && export SUDO_USER=orangepi && {block}'],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    target = sudoers_dir / "ptc-smartvoice-time"
    assert log_file.is_file(), f"visudo -cf was not called in {sh_rel}"
    assert "-cf" in log_file.read_text(encoding="utf-8")
    if visudo_rc == 0:
        assert res.returncode == 0, res.stderr
        assert target.is_file()
        assert "orangepi ALL=(root) NOPASSWD:" in target.read_text(encoding="utf-8")
    else:
        assert res.returncode != 0
        assert not target.exists(), "target sudoers file must not be written when visudo fails"


@pytest.mark.skipif(not BASH_BIN, reason="bash runtime not installed")
@pytest.mark.parametrize("sh_rel", ["setup/child-orangepi/install_child.sh", "scripts/setup_child.sh"])
def test_installer_journald_writes_size_cap(tmp_path, sh_rel):
    lines = (ROOT / sh_rel).read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if "journald.conf.d" in l and l.startswith("mkdir "))
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "EOF")
    block = "\n".join(lines[start : end + 1]).replace("/etc/systemd/journald.conf.d", f"{tmp_path.as_posix()}/journald.conf.d")

    res = subprocess.run([BASH_BIN, "-lc", block], capture_output=True, text=True, timeout=10, check=False)
    assert res.returncode == 0, res.stderr
    conf = tmp_path / "journald.conf.d" / "ptc-size.conf"
    assert conf.is_file()
    content = conf.read_text(encoding="utf-8")
    assert "[Journal]" in content
    assert "SystemMaxUse=50M" in content
