"""หน้าแก้ไขโค้ด (app/codeedit), ตัวป้องกัน (setup/code-guard) และการเชื่อมกับเครื่องแม่"""

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api import main, security
from app.codeedit import CodeEditSettings, access, build_router, checks, page_response, pi
from app.codeedit.diff import file_diff
from app.codeedit.files import CodeEditError, locate, to_bytes, to_text
from app.codeedit.store import Store
from app.core import config
from app.db import database

ROOT = config.BASE_DIR
GUARD = ROOT / "setup" / "code-guard" / "guard.py"
PASSWORD = "code-page-password"
HEADERS = {"X-Code-Edit": "1"}
PUBLIC = {"x-forwarded-for": "203.0.113.9"}
FUNNEL = {**PUBLIC, "x-forwarded-proto": "https"}


def make_hash(password: str, rounds: int = 200_000) -> str:
    return f"pbkdf2_sha256${rounds}$abcdefgh1234${hashlib.pbkdf2_hmac('sha256', password.encode(), b'abcdefgh1234', rounds).hex()}"


PASSWORD_HASH = make_hash(PASSWORD)


# ---- a small program with the page mounted like on the Pi ----


class Site:
    def __init__(self, tmp: Path) -> None:
        self.root, self.data = tmp / "program", tmp / "data"
        for path, text in {
            "app/a.py": "x = 1\n", "app/b.sh": "echo hi\r\necho there\r\n", "app/codeedit/routes.py": "secret = 1\n",
            "app/db/database.py": "y = 2\n", "static/index.html": "<html>\n<!--#include dashboard/js/a.js -->\n</html>\n",
            "static/dashboard/js/a.js": "function a() { return 1; }\n", "static/code/core.js": "1;\n",
            "static/login.html": '<input type="password"><script>fetch("/api/auth/login")</script>\n',
            "setup/code-guard/guard.py": "z = 1\n", ".env": "ADMIN_PASSWORD=hidden\n", "main.py": "1\n",
        }.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_bytes(text.encode())
        self.data.mkdir()
        self.busy: str | None = None
        self.guard, self.hash, self.restarts, self.audit = True, PASSWORD_HASH, [], []
        self.settings = CodeEditSettings(
            root=self.root, data_dir=self.data / "code-edit", folders=("app", "static"), mode="pi",
            busy_reason=lambda: self.busy, restart=lambda: self.restarts.append(1), guard_ready=lambda: self.guard,
            password_hash=lambda: self.hash, is_login_password=lambda p: p == "login-password",
            audit=lambda *entry: self.audit.append(entry),
        )
        self.store = Store(self.settings)
        self.app = FastAPI()
        self.app.include_router(build_router(self.settings, pi.authorize))

    def client(self, user: str = "admin") -> TestClient:
        client = TestClient(self.app, headers=HEADERS, client=("127.0.0.1", 50000))
        cookie = security.create_session_cookie(user, security.get_session_secret(config.load_runtime_config()))
        client.cookies.set(security.SESSION_COOKIE_NAME, cookie)
        return client

    def live(self, path: str) -> bytes:
        return (self.root / path).read_bytes()


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setattr(checks, "rehearse", lambda _stage: [])
    return Site(tmp_path)


@pytest.fixture
def web(site):
    with site.client() as client:
        assert client.post("/api/code/unlock", json={"password": PASSWORD}).status_code == 200
        yield client


def save(web, path, text, rev=""):
    return web.put("/api/code/draft", json={"path": path, "text": text, "rev": rev})


def check(web) -> dict:
    assert web.post("/api/code/check", json={}).status_code == 200
    return finished_job(web)


def finished_job(web) -> dict:
    for _ in range(200):
        job = web.get("/api/code/state").json()["job"]
        if not job["running"]:
            return job
        time.sleep(0.02)
    raise AssertionError("job never finished")


def publish(web, note="ทดสอบ"):
    job = check(web)
    assert job["ok"], job
    return web.post("/api/code/publish", json={"note": note, "fingerprint": job["fingerprint"]})


# ---- who gets in ----


def test_nothing_is_readable_without_login_and_code_password(site):
    stranger = TestClient(site.app, headers=HEADERS)
    for path in ("state", "files", "file?path=app/a.py", "search?q=secret", "diff", "versions"):
        assert stranger.get(f"/api/code/{path}").status_code == 401, path
    signed_in = site.client()
    for path in ("files", "file?path=app/a.py", "search?q=secret", "diff", "versions"):
        assert signed_in.get(f"/api/code/{path}").status_code == 423, path
    for path in ("check", "publish", "restore", "draft/discard", "draft/keep-mine"):
        assert signed_in.post(f"/api/code/{path}", json={}).status_code == 423, path
    assert save(signed_in, "app/a.py", "x = 2\n").status_code == 423
    assert signed_in.get("/api/code/state").json() == {"mode": "pi", "enabled": True, "unlocked": False}


def test_api_key_alone_is_refused_even_on_the_real_server(monkeypatch, tmp_path):
    monkeypatch.setenv("PA_API_KEY", "the-key")
    monkeypatch.setenv("ADMIN_PASSWORD", "login-password")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    database.init_db()
    client = TestClient(main.app, headers={**HEADERS, "x-api-key": "the-key"})
    assert client.get("/api/schedules").status_code != 401
    assert client.get("/api/code/state").status_code == 401
    assert client.get("/api/code/files").status_code == 401


def test_page_stays_closed_without_a_strong_hash(site):
    for bad in ("", "plain", make_hash(PASSWORD, 100_000), PASSWORD_HASH.upper(), "sha256$" + "0" * 64):
        site.hash = bad
        client = site.client()
        assert client.get("/api/code/state").json()["enabled"] is False
        assert client.post("/api/code/unlock", json={"password": PASSWORD}).status_code == 423


def test_unlock_cookie_is_strict_and_bound_to_the_session(site):
    first = site.client("admin")
    answer = first.post("/api/code/unlock", json={"password": PASSWORD})
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/code" in cookie
    assert first.get("/api/code/files").status_code == 200
    other = site.client("someone-else")
    other.cookies.set(access.COOKIE, first.cookies.get(access.COOKIE), path="/api/code")
    assert other.get("/api/code/files").status_code == 423
    assert first.cookies.get(access.COOKIE) not in (site.settings.data_dir / "unlocks.json").read_text()


def test_unlock_ends_after_30_idle_minutes_and_on_lock_and_on_new_password(site, web, monkeypatch):
    real = time.time
    monkeypatch.setattr(access.time, "time", lambda: real() + 29 * 60)
    assert web.get("/api/code/files").status_code == 200
    monkeypatch.setattr(access.time, "time", lambda: real() + 58 * 60)
    # Asking for the state is not activity.
    assert web.get("/api/code/state").json()["unlocked"] is True
    monkeypatch.setattr(access.time, "time", lambda: real() + 60 * 60)
    assert web.get("/api/code/files").status_code == 423
    monkeypatch.setattr(access.time, "time", real)
    assert web.post("/api/code/unlock", json={"password": PASSWORD}).status_code == 200
    assert web.post("/api/code/lock", json={}).status_code == 200
    assert web.get("/api/code/files").status_code == 423
    assert web.post("/api/code/unlock", json={"password": PASSWORD}).status_code == 200
    site.hash = make_hash("another-password")
    assert web.get("/api/code/files").status_code == 423


def test_guessing_is_stopped_even_from_changing_addresses_and_sessions(site):
    for number in range(5):
        guesser = site.client(f"user-{number}")
        answer = guesser.post("/api/code/unlock", json={"password": f"wrong-{number}"}, headers={**FUNNEL, "x-forwarded-for": f"203.0.113.{number}"})
        assert answer.status_code == 403
    assert site.client().post("/api/code/unlock", json={"password": PASSWORD}).status_code == 429
    assert [entry[3] for entry in site.audit] == ["DENIED"] * 4 + ["LOCKED"]


def test_code_password_must_differ_from_the_login(site):
    site.hash = make_hash("login-password")
    assert site.client().post("/api/code/unlock", json={"password": "login-password"}).status_code == 403


def test_other_websites_cannot_send_commands(site, web):
    body = {"path": "app/a.py", "text": "x = 2\n", "rev": ""}
    raw = json.dumps(body)
    assert web.put("/api/code/draft", json=body, headers={"X-Code-Edit": ""}).status_code == 403
    assert web.put("/api/code/draft", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert web.put("/api/code/draft", content=raw, headers={"Content-Type": "text/plain"}).status_code == 415
    assert web.put("/api/code/draft", data=body).status_code == 415
    assert web.get("/api/code/files", headers={"X-Code-Edit": ""}).status_code == 403
    assert site.store.drafts() == []


def test_internet_needs_https(site, web):
    assert web.get("/api/code/files", headers=PUBLIC).status_code == 403
    assert web.get("/api/code/files", headers=FUNNEL).status_code == 200
    for address, scheme, headers, allowed in (
        ("8.8.8.8", "http", {}, False), ("192.168.1.20", "http", {}, True), ("127.0.0.1", "http", FUNNEL, True),
        ("127.0.0.1", "http", PUBLIC, False), ("192.168.1.20", "http", FUNNEL, False), ("8.8.8.8", "https", {}, True),
    ):
        request = Request({
            "type": "http", "scheme": scheme, "client": (address, 1), "server": ("pi", 80), "path": "/", "query_string": b"",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        })
        if allowed:
            access.require_safe_connection(request)
        else:
            with pytest.raises(CodeEditError):
                access.require_safe_connection(request)


def test_huge_bodies_are_refused(web):
    assert save(web, "app/a.py", "x" * (4 * 1024 * 1024)).status_code == 413
    assert save(web, "app/a.py", "#" + "x" * (1024 * 1024)).status_code == 413


def test_on_the_pc_the_setup_program_decides_who_gets_in(site):
    async def studio_token(request: Request) -> None:
        if request.headers.get("x-studio-token") != "token":
            raise HTTPException(401)

    (site.root / "docs").mkdir()
    (site.root / "docs/a.md").write_bytes(b"old\n")
    app = FastAPI()
    app.include_router(build_router(CodeEditSettings(
        root=site.root, data_dir=site.data / "pc", folders=("app", "static", "docs"), mode="pc", busy_reason=lambda: None,
    ), studio_token))
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/api/code/files").status_code == 401
        client.headers["x-studio-token"] = "token"
        assert client.get("/api/code/state").json()["unlocked"] is True
        save(client, "docs/a.md", "new\n")
        save(client, "app/a.py", "x = 2\n")
        answer = publish(client)
        assert answer.json()["restarting"] is False
        assert site.live("docs/a.md") == b"new\n" and site.live("app/a.py") == b"x = 2\n"


# ---- which files ----


@pytest.mark.parametrize("path", [
    "../.env", ".env", "app/../.env", "app/../../data/x.py", "/etc/passwd.txt", "C:/Windows/x.txt", "app\\a.py", "app//a.py", "app/./a.py",
    "main.py", "setup/code-guard/guard.py", "app/codeedit/routes.py", "app/CodeEdit/routes.py", "static/code/core.js", "static/code/new.js",
    "app/.hidden.py", "app/a.py/", "app/a.py ", "app/a.py.", "app/a.py::$DATA", "app/con.py", "app/a.db", "app/a", "app", "app/a.py\x00.txt",
    "app/__pycache__/a.py", "app/missing/a.py", "data/code-edit/x.json", "app/CODEED~1/routes.py", "", "app/%2e%2e/.env",
])
def test_paths_outside_the_allowed_files_are_refused(site, web, path):
    assert save(web, path, "x = 2\n").status_code in (403, 404, 422)
    assert web.get("/api/code/file", params={"path": path}).status_code in (403, 404)
    assert site.store.drafts() == []


def test_symlinks_are_refused(site, web, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("x = 1\n")
    try:
        (site.root / "app" / "link.py").symlink_to(site.root / "main.py")
        (site.root / "app" / "folder").symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows without the symlink right: a junction is the same trick for a folder.
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(site.root / "app" / "folder"), str(outside)], capture_output=True)
        if done.returncode:
            pytest.skip("cannot create links here")
    for path in ("app/link.py", "app/folder/x.py", "app/folder/new.py"):
        if path == "app/link.py" and not os.path.lexists(site.root / path):
            continue
        assert save(web, path, "x = 2\n").status_code in (403, 404), path
    assert "app/folder/x.py" not in [f["path"] for f in web.get("/api/code/files").json()["files"]]


def test_file_list_and_search_never_show_protected_files(web):
    listed = [f["path"] for f in web.get("/api/code/files").json()["files"]]
    assert set(listed) == {"app/a.py", "app/b.sh", "app/db/database.py", "static/index.html", "static/dashboard/js/a.js", "static/login.html"}
    assert web.get("/api/code/search", params={"q": "secret"}).json()["hits"] == []
    assert web.get("/api/code/search", params={"q": "RETURN 1"}).json()["hits"][0]["line"] == 1


def test_line_endings_and_bom_are_kept():
    live = b"\xef\xbb\xbfa\r\nb\r\n"
    assert to_text(live) == "a\nb\n"
    assert to_bytes("a\nc\n", live) == b"\xef\xbb\xbfa\r\nc\r\n"
    assert to_bytes("a\nc\n", b"a\nb\n") == b"a\nc\n"


# ---- drafts ----


def test_drafts_survive_and_never_touch_live_files(site, web):
    rev = save(web, "app/a.py", "x = 2\n").json()["rev"]
    assert site.live("app/a.py") == b"x = 1\n"
    again = web.get("/api/code/file", params={"path": "app/a.py"}).json()
    assert (again["text"], again["live"], again["rev"]) == ("x = 2\n", "x = 1\n", rev)
    assert save(web, "app/a.py", "x = 3\n", rev="").status_code == 409  # another window has an older copy
    assert save(web, "app/a.py", "x = 1\n", rev=rev).json()["rev"] == ""  # same as live again: no draft left
    assert site.store.drafts() == []


def test_changed_live_file_is_a_conflict_until_the_user_decides(site, web):
    save(web, "static/dashboard/js/a.js", "let mine = 1;\n")
    (site.root / "static/dashboard/js/a.js").write_bytes(b"let theirs = 1;\n")
    job = check(web)
    assert not job["ok"] and job["problems"][0]["path"] == "static/dashboard/js/a.js"
    assert web.get("/api/code/files").json()["drafts"][0]["conflict"] is True
    assert web.post("/api/code/draft/keep-mine", json={"path": "static/dashboard/js/a.js"}).status_code == 200
    assert publish(web).status_code == 200
    assert site.live("static/dashboard/js/a.js") == b"let mine = 1;\n"


# ---- check and publish ----


def test_publish_needs_a_passing_check_of_exactly_these_drafts(site, web):
    rev = save(web, "app/a.py", "x = 2\n").json()["rev"]
    unchecked = web.post("/api/code/publish", json={"note": "x", "fingerprint": "0" * 64})
    assert unchecked.status_code == 409
    fingerprint = check(web)["fingerprint"]
    save(web, "app/a.py", "x = 666\n", rev)
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": fingerprint}).status_code == 409
    fingerprint = check(web)["fingerprint"]
    (site.root / "app/db/database.py").write_text("y = 3\n")  # another file of the program changed after the check
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": fingerprint}).status_code == 409
    assert web.post("/api/code/publish", json={"note": " ", "fingerprint": fingerprint}).status_code == 422
    assert site.live("app/a.py") == b"x = 1\n" and site.restarts == []


def test_failed_check_cannot_be_published(site, web):
    save(web, "app/a.py", "x = (1\n")
    job = check(web)
    assert job["problems"] == [{"path": "app/a.py", "line": 1, "message": "วงเล็บไม่ครบ เปิด ( ไว้แต่ไม่ได้ปิด", "detail": "'(' was never closed"}]
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": job["fingerprint"]}).status_code == 409


def test_static_publish_is_live_at_once_and_keeps_line_endings(site, web):
    save(web, "app/b.sh", "echo bye\necho there\n")
    answer = publish(web, "เปลี่ยนคำ")
    assert answer.json()["restarting"] is False
    assert site.live("app/b.sh") == b"echo bye\r\necho there\r\n"
    version = web.get("/api/code/versions").json()["versions"][0]
    assert (version["status"], version["note"], version["by"]) == ("live", "เปลี่ยนคำ", "admin")
    assert site.store.drafts() == [] and site.store.pending() is None
    assert [e[1] for e in site.audit] == ["CODE_UNLOCK", "CODE_PUBLISH"]


def test_python_publish_restarts_and_blocks_a_second_one(site, web):
    save(web, "app/a.py", "x = 2\n")
    answer = publish(web)
    assert answer.json()["restarting"] is True
    assert site.store.pending() == {"version": answer.json()["version"], "state": "restarting", "starts": 0}
    assert web.post("/api/code/check", json={}).status_code == 409
    time.sleep(1.5)
    assert site.restarts == [1]
    site.store.finish(answer.json()["version"])
    assert site.store.drafts() == []


def test_restart_waits_for_an_announcement(site, web):
    save(web, "app/a.py", "x = 2\n")
    job = check(web)
    site.busy = "กำลังประกาศ"
    answer = web.post("/api/code/publish", json={"note": "x", "fingerprint": job["fingerprint"]})
    assert (answer.status_code, answer.json()["detail"]) == (409, "กำลังประกาศ")
    assert site.live("app/a.py") == b"x = 1\n"
    site.busy = None
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": job["fingerprint"]}).status_code == 200
    site.busy = "กำลังประกาศ"  # one that starts in the second before the restart
    time.sleep(1.5)
    assert site.restarts == [] and web.get("/api/code/state").json()["waiting_for"] == "กำลังประกาศ"
    site.busy = None
    time.sleep(2.5)
    assert site.restarts == [1]


def test_python_is_read_only_without_the_guard(site, web):
    save(web, "app/a.py", "x = 2\n")
    fingerprint = check(web)["fingerprint"]
    site.guard = False
    assert save(web, "app/db/database.py", "y = 3\n").status_code == 403
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": fingerprint}).status_code == 403
    assert "ตัวป้องกัน" in web.get("/api/code/state").json()["python_locked"]
    assert site.live("app/a.py") == b"x = 1\n"


def test_publish_is_refused_during_a_program_update(site, web):
    save(web, "app/b.sh", "echo new\n")
    fingerprint = check(web)["fingerprint"]
    site.store.update_lock.touch()
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": fingerprint}).status_code == 409


def test_failed_write_puts_every_file_back(site, web, monkeypatch):
    save(web, "app/b.sh", "echo new\n")
    save(web, "static/dashboard/js/a.js", "let b = 1;\n")
    job = check(web)
    real, calls = Store._write_live, []

    def second_write_fails(self, path, data):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk")
        real(self, path, data)

    monkeypatch.setattr(Store, "_write_live", second_write_fails)
    assert web.post("/api/code/publish", json={"note": "x", "fingerprint": job["fingerprint"]}).status_code == 500
    assert site.live("app/b.sh").startswith(b"echo hi") and site.live("static/dashboard/js/a.js").startswith(b"function a")
    assert site.store.pending() is None and len(site.store.drafts()) == 2


def test_restore_goes_back_and_forward_and_removes_new_files(site, web):
    path = "static/dashboard/js/a.js"
    save(web, path, "let one = 1;\n")
    first = publish(web, "หนึ่ง").json()["version"]
    save(web, path, "let two = 2;\n")
    save(web, "static/new.html", "<p>new</p>\n")
    second = publish(web, "สอง").json()["version"]
    assert web.post("/api/code/restore", json={"version": first}).status_code == 200
    assert finished_job(web)["ok"]
    assert site.live(path) == b"let one = 1;\n" and not (site.root / "static/new.html").exists()
    assert web.post("/api/code/restore", json={"version": "start"}).status_code == 200
    assert finished_job(web)["ok"]
    assert site.live(path) == b"function a() { return 1; }\n"
    assert web.post("/api/code/restore", json={"version": second}).status_code == 200
    assert finished_job(web)["ok"]
    assert site.live(path) == b"let two = 2;\n" and site.live("static/new.html") == b"<p>new</p>\n"
    (site.root / path).write_text("changed by an update")
    refused = web.post("/api/code/restore", json={"version": first})
    assert refused.status_code == 409 and site.live(path) == b"changed by an update"


def test_only_twenty_versions_are_kept(site, web):
    for number in range(22):
        site.store.prepare()
        site.store.publish({"app/b.sh": f"echo {number}\n".encode()}, str(number), "admin", "publish", False)
    versions = site.store.versions()
    assert len(versions) == 20 and versions[0]["note"] == "21"
    assert len(list(site.store.versions_dir.iterdir())) == 20


# ---- what the checks find ----


@pytest.mark.parametrize("path,text,line,words", [
    ("app/x.py", "def f()\n    return 1\n", 1, "ขาดเครื่องหมาย :"),
    ("app/x.py", "a = 1\n  b = 2\n", 2, "ย่อหน้า"),
    ("app/x.py", "def f():\n    return missing_name\n", 2, "missing_name"),
    ("app/x.py", "a = 'abc\n", 1, "คำพูด"),
    ("static/x.js", "function a() {\n  if (b) {\n}\n", 1, "วงเล็บไม่ครบ"),
    ("static/x.js", "const a = `x ${b\n", 1, "วงเล็บไม่ครบ"),
    ("static/x.js", "const a = 'x\n", 1, "คำพูด"),
    ("static/x.css", ".a { color: red;\n.b { }\n", 1, "วงเล็บไม่ครบ"),
    ("static/x.json", '{"a": 1,}\n', 1, "JSON"),
    ("static/x.svg", "<svg><g></svg>", 1, "แท็ก"),
    ("static/login.html", "<p>hello</p>", 1, "เข้าสู่ระบบ"),
])
def test_mistakes_are_explained_with_their_line(path, text, line, words):
    found = checks.check_file(path, text)
    assert len(found) == 1 and found[0]["line"] == line and words in found[0]["message"], found


def test_correct_code_gives_no_false_alarms():
    """Every Python and JavaScript file of the project passes, including regexes and nested templates."""
    for folder in ("app", "tools"):
        for path in (ROOT / folder).rglob("*.py"):
            assert checks.check_file(path.as_posix(), to_text(path.read_bytes())) == [], path
    for path in (ROOT / "static").rglob("*.js"):
        assert checks.check_file(path.as_posix(), to_text(path.read_bytes())) == [], path
    assert checks.check_brackets("x.js", "const r = /[/\"(]/g; const s = `a ${b ? `}${c}` : '{'} (`; x = a / b / c;", "js") == []


def test_missing_page_part_is_reported(site):
    found = checks.check_changes(site.settings, {"static/index.html": b"<html>\n<!--#include dashboard/js/gone.js -->\n</html>\n"})
    assert found[0]["line"] == 2 and "gone.js" in found[0]["message"]


def _real_settings(tmp_path: Path) -> CodeEditSettings:
    data = tmp_path / "code-edit"
    data.mkdir()
    return CodeEditSettings(root=ROOT, data_dir=data, folders=("app", "static"), mode="pi", busy_reason=lambda: None)


def _edited(path: str, old: str, new: str) -> dict[str, bytes]:
    text = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
    assert old.encode() in text, old
    return {path: text.replace(old.encode(), new.encode(), 1)}


@pytest.mark.parametrize("path,old,new,words", [
    ("app/api/main.py", "logger = logging", "logger = logging", ""),
    ("app/api/main.py", "logger = logging", "raise RuntimeError('boom')\nlogger = logging", "RuntimeError"),
    ("app/api/main.py", "    database.init_db()\n", "    database.init_db()\n    1 / 0\n", "ZeroDivisionError"),
    ("app/api/main.py", "database.list_nodes()", "database.lst_nodes()", "database.lst_nodes"),
    ("app/api/main.py", "    code_page.build(\n", "    (lambda _busy: device_routes.APIRouter())(\n", "/code"),
    ("app/api/security.py", "    if not is_trusted_local_request(request):\n        return True\n    has", "    return False\n    has", "ล็อกอินหลุด"),
    ("app/scheduler/scheduler_engine.py", "        triggered_jobs: list[dict[str, Any]] = []", "        triggered_jobs = now.nothing", "ไม่มีเสียงออก"),
])
def test_rehearsal_of_the_real_program(tmp_path, path, old, new, words):
    """Runs the edited program for real: login, daily pages and one simulated announcement."""
    settings = _real_settings(tmp_path)
    before = (ROOT / path).read_bytes()
    found = checks.check_changes(settings, _edited(path, old, new))
    if words:
        assert found and words in json.dumps(found, ensure_ascii=False), found
    else:
        assert found == []
    assert (ROOT / path).read_bytes() == before
    assert not (settings.data_dir / "stage").exists()


def test_diff_is_short_for_a_small_change_in_a_large_file():
    before = "\n".join(str(i) for i in range(5000))
    result = file_diff("a", before, before.replace("2500\n", "changed\n", 1))
    assert (result["added"], result["removed"]) == (1, 1) and len(result["rows"]) == 10
    changed = next(r for r in result["rows"] if r["kind"] == "add")
    assert (changed["new"], changed["text"]) == (2501, "changed")


# ---- on the real server ----


def test_page_has_a_strict_policy_and_no_project_content():
    answer = TestClient(main.app).get("/code")
    policy = answer.headers["content-security-policy"]
    assert answer.status_code == 200 and "script-src 'self';" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
    assert "STUDIO_TOKEN" not in answer.text
    assert "window.STUDIO_TOKEN=\"a\\u003c/script>\"" in page_response("a</script>").body.decode()
    public = "".join(p.read_text("utf-8") for p in (ROOT / "static" / "code").glob("*.*") if p.suffix != ".png")
    assert "tts_thai" not in public and "scheduler_engine" not in public and "https://" not in public


def test_settings_screen_links_to_the_page():
    assert 'href="/code"' in (ROOT / "static/dashboard/html/15-screen-settings.html").read_text("utf-8")


def test_busy_three_minutes_before_an_announcement(monkeypatch):
    now = datetime(2027, 1, 4, 7, 58)

    def calendar(**_dates):
        base = {"enabled": True, "is_suspended": False, "profile_name": "p", "date": "2027-01-04"}
        return [base | {"estimated_actual_start_time": "08:00:00"}, base | {"estimated_actual_start_time": "12:00:00", "enabled": False}]

    monkeypatch.setattr(database, "get_active_schedule_profile", lambda: "p")
    assert "08:00" in pi.upcoming_announcement(calendar, now)
    assert pi.upcoming_announcement(calendar, now - timedelta(minutes=2)) is None
    assert pi.upcoming_announcement(calendar, now + timedelta(minutes=3)) is None

    def announcing():
        raise HTTPException(409)

    assert "กำลังประกาศ" in pi.busy_check(announcing, lambda **_: [])()
    assert pi.busy_check(lambda: None, lambda **_: [])() is None


# ---- the guard, run for real as a separate process ----


class Program:
    """A tiny web server in place of the real program, plus what systemd does around it."""

    SOURCE = """import http.server, pathlib, sys, threading, time
{extra}
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"{name}")
    def log_message(self, *a): pass
def confirm():
    time.sleep(0.4); pathlib.Path(sys.argv[2]).unlink(missing_ok=True)
threading.Thread(target=confirm, daemon=True).start()
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""

    def __init__(self, tmp: Path) -> None:
        self.site = Site(tmp)
        self.store = self.site.store
        self.store.prepare()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        (self.site.root / "app/a.py").write_text(self.source("old"))

    def source(self, name: str, extra: str = "") -> str:
        return self.SOURCE.replace("{name}", name).replace("{extra}", extra)

    def publish(self, name: str, extra: str = "") -> str:
        changes = {"app/a.py": self.source(name, extra).encode(), "app/new.py": b"n = 1\n"}
        return self.store.publish(changes, name, "admin", "publish", True)["id"]

    def guard(self, command: str, *more: str) -> str:
        done = subprocess.run(
            [sys.executable, "-I", str(GUARD), command, "--root", str(self.site.root), "--data", str(self.store.settings.data_dir), *more],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    def run_like_systemd(self, seconds: float = 12) -> str:
        """ExecStartPre=-guard start, start, Restart=always, watch unit. Returns what the program finally answers."""
        end, process, watch = time.monotonic() + seconds, None, None
        try:
            while time.monotonic() < end:
                if process is None or process.poll() is not None:
                    first = "first start" in self.guard("start")
                    process = subprocess.Popen([sys.executable, str(self.site.root / "app/a.py"), str(self.port), str(self.store.marker)], stderr=subprocess.DEVNULL)
                    if first:
                        watch = subprocess.Popen(
                            [sys.executable, "-I", str(GUARD), "watch", "--seconds", "3", "--root", str(self.site.root), "--data", str(self.store.settings.data_dir)],
                            stdout=subprocess.PIPE,
                        )
                if watch and watch.poll() is not None:
                    if b"restored" in watch.stdout.read():
                        process.kill()
                        process.wait()
                    watch = None
                try:
                    answer = urllib.request.urlopen(f"http://127.0.0.1:{self.port}", timeout=0.5).read().decode()
                    if not self.store.marker.exists():
                        return answer
                except OSError:
                    pass
                time.sleep(0.1)
            return "no answer"
        finally:
            for running in (process, watch):
                if running:
                    running.kill()
                    running.wait()

    def status(self, version: str) -> tuple[str, str]:
        meta = self.store.version(version)
        return meta["status"], meta["reason"]


@pytest.fixture
def program(tmp_path):
    return Program(tmp_path)


def test_guard_leaves_a_healthy_version_alone(program):
    program.publish("new")
    assert program.run_like_systemd() == "new"
    assert (program.site.root / "app/new.py").exists()


def test_guard_rolls_back_a_crash_at_import(program):
    version = program.publish("new", "raise RuntimeError('boom')")
    assert program.run_like_systemd() == "old"
    assert program.status(version)[0] == "rolled_back" and "ปิดตัวเอง" in program.status(version)[1]
    assert not (program.site.root / "app/new.py").exists()


def test_guard_rolls_back_a_version_that_hangs(program):
    version = program.publish("new", "time.sleep(600)")
    assert program.run_like_systemd(20) == "old"
    assert "ค้าง" in program.status(version)[1]


def test_guard_repairs_a_power_cut_in_the_middle_of_a_publish(program, monkeypatch):
    class PowerCut(BaseException):
        pass

    real, written = Store._write_live, []

    def cut_after_one_file(self, path, data):
        if written:
            raise PowerCut
        written.append(path)
        real(self, path, data)

    monkeypatch.setattr(Store, "_write_live", cut_after_one_file)
    with pytest.raises(PowerCut):
        program.publish("half")
    assert "half" in (program.site.root / "app/a.py").read_text()
    assert program.run_like_systemd() == "old"
    version = program.store.versions()[0]["id"]
    assert "เครื่องดับ" in program.status(version)[1]


def test_guard_run_twice_changes_nothing_more(program):
    program.publish("new", "raise RuntimeError")
    program.guard("start")
    assert "restored" in program.guard("start")
    after = (program.site.root / "app/a.py").read_bytes()
    assert program.guard("start") == "" and program.guard("settle") == ""
    assert (program.site.root / "app/a.py").read_bytes() == after == program.source("old").replace("\n", os.linesep).encode()


@pytest.mark.parametrize("damage", [b"", b"{not json", b"[]", b"\x00\xff" * 50, b'{"version": "../../x", "state": "applying"}', b'{"version": 5, "state": null}'])
def test_guard_survives_a_damaged_marker(program, damage):
    program.publish("new", "raise RuntimeError")
    program.store.marker.write_bytes(damage)
    program.guard("start")
    assert not program.store.marker.exists()
    assert "RuntimeError" not in (program.site.root / "app/a.py").read_text()


def test_guard_never_fails_and_never_writes_outside(program, tmp_path):
    version = program.publish("new")
    folder = program.store.versions_dir / version
    meta = json.loads((folder / "meta.json").read_text("utf-8"))
    victim = program.site.root / ".env"
    meta["files"] = [{"path": p, "before_sha": ""} for p in ("../outside.txt", ".env", "app/../.env", "/etc/passwd", "app\\..\\.env")] + meta["files"]
    (folder / "meta.json").write_text(json.dumps(meta))
    program.guard("settle")
    assert victim.exists() and "old" in (program.site.root / "app/a.py").read_text()
    shutil.rmtree(program.store.settings.data_dir)
    program.guard("start")
    program.store.prepare()
    program.store.marker.mkdir()  # nothing sensible can be done with this, but the service must still start
    program.guard("start")


def test_guard_does_not_restore_a_damaged_backup(program):
    version = program.publish("new")
    (program.store.versions_dir / version / "before/app/a.py").write_text("garbage")
    program.guard("settle")
    assert "new" in (program.site.root / "app/a.py").read_text() and "คืนไฟล์ไม่ได้ 1" in program.status(version)[1]


# ---- the program confirms itself ----


def _confirm(site, monkeypatch, wrong: list[str]) -> list[str]:
    import asyncio

    restarts: list[str] = []
    site.store.prepare()
    site.store.publish({"app/a.py": b"x = 2\n"}, "n", "admin", "publish", True)
    monkeypatch.setattr(pi, "HEALTHY_SECONDS", 3.0)
    monkeypatch.setattr(pi, "GIVE_UP_SECONDS", 5.0)
    monkeypatch.setattr(database, "log_audit", lambda *a: None)

    async def paths(_app, _cookie):
        return wrong

    monkeypatch.setattr(pi.probe, "broken_paths", paths)
    asyncio.run(pi.confirm_when_healthy(None, site.store, lambda: restarts.append("restart")))
    return restarts


def test_marker_is_cleared_only_after_staying_healthy(site, monkeypatch):
    started = time.monotonic()
    assert _confirm(site, monkeypatch, []) == []
    assert time.monotonic() - started >= 3 and site.store.pending() is None and site.store.versions()[0]["status"] == "live"


def test_unhealthy_program_asks_for_the_rollback_with_a_reason(site, monkeypatch):
    assert _confirm(site, monkeypatch, ["/api/schedules (500)"]) == ["restart"]
    assert "/api/schedules" in site.store.pending()["reason"]


# ---- enable.sh, with a pretend systemctl and curl ----


BASH = next((p for p in (r"C:\Program Files\Git\bin\bash.exe", "/bin/bash") if Path(p).exists()), None)


@pytest.fixture
def pi_box(tmp_path):
    if BASH is None:
        pytest.skip("needs bash")
    app, tools = tmp_path / "opt", tmp_path / "bin"
    for folder in (app / "app/codeedit", app / "static/code", tools, tmp_path / "units"):
        folder.mkdir(parents=True)
    (app / "static/code/index.html").write_text("x")
    (app / ".env").write_bytes(b"NODE_TOKEN=a$b\nADMIN_PASSWORD=login-password\n# note\nLAST='x y'")
    (tools / "systemctl").write_bytes(b'#!/bin/sh\necho "$@" >> "$LOG"\n')
    (tools / "curl").write_bytes(b'#!/bin/sh\n[ ! -e "$SICK" ]\n')
    (tools / "sleep").write_bytes(b"#!/bin/sh\n")

    def run(*args, stdin=""):
        as_posix = lambda p: re.sub(r"^([A-Za-z]):", lambda m: f"/{m[1].lower()}", Path(p).as_posix())  # noqa: E731
        env = {
            **os.environ, "PYTHONUTF8": "1", "APP_DIR": app.as_posix(), "DATA_DIR": (tmp_path / "data").as_posix(), "LIB_DIR": (tmp_path / "lib").as_posix(),
            "UNIT_DIR": (tmp_path / "units").as_posix(), "PY": as_posix(sys.executable), "HEALTH_TRIES": "2",
            "LOG": (tmp_path / "log").as_posix(), "SICK": (tmp_path / "sick").as_posix(),
        }
        command = f'export PATH="{as_posix(tools)}:$PATH"; exec bash "{(ROOT / "setup/code-guard/enable.sh").as_posix()}" "$@"'
        done = subprocess.run([BASH, "-c", command, "x", *args], input=stdin.encode(), capture_output=True, env=env, timeout=60)
        return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")

    run.app, run.tmp = app, tmp_path
    return run


def test_enable_script_turns_the_page_on_and_off(pi_box):
    before = (pi_box.app / ".env").read_bytes()
    code, out, err = pi_box(stdin=PASSWORD_HASH + "\n")
    assert code == 0 and out.strip().endswith("CODE_EDIT_ON"), out + err
    assert (pi_box.app / ".env").read_bytes() == before + f"\nCODE_EDIT_PASSWORD_HASH='{PASSWORD_HASH}'\n".encode()
    assert config._parse_dotenv_file(pi_box.app / ".env")["CODE_EDIT_PASSWORD_HASH"] == PASSWORD_HASH
    drop_in = (pi_box.tmp / "units/ptc-smartvoice-master.service.d/code-guard.conf").read_text()
    assert re.search(r"^ExecStartPre=-/\S*timeout 40 \S+ -I \S+/guard.py start --root ", drop_in, re.M)
    assert (pi_box.tmp / "lib/guard.py").read_bytes() == GUARD.read_bytes().replace(b"\r", b"")
    assert (pi_box.tmp / "log").read_text().splitlines() == ["daemon-reload", "restart ptc-smartvoice-master"]
    assert PASSWORD_HASH not in out + err
    code, out, _ = pi_box(stdin=make_hash("another-password") + "\n")  # changing the password keeps one line
    assert code == 0 and (pi_box.app / ".env").read_bytes().count(b"CODE_EDIT_PASSWORD_HASH") == 1
    code, out, err = pi_box("--off")
    assert code == 0 and "CODE_EDIT_OFF" in out, out + err
    assert (pi_box.app / ".env").read_bytes() == before + b"\n"
    assert not (pi_box.tmp / "units/ptc-smartvoice-master.service.d").exists()
    assert not list(pi_box.app.glob(".env.*"))


@pytest.mark.parametrize("line", ["", "password", make_hash(PASSWORD, 100_000), PASSWORD_HASH + "'; rm -rf x", "$(reboot)", make_hash("login-password")])
def test_enable_script_refuses_bad_input(pi_box, line):
    before = (pi_box.app / ".env").read_bytes()
    code, out, _ = pi_box(stdin=line + "\n")
    assert code == 1 and out.strip().endswith("CODE_EDIT_FAILED")
    assert (pi_box.app / ".env").read_bytes() == before and not list(pi_box.app.glob(".env.*"))


def test_enable_script_puts_everything_back_when_the_program_does_not_start(pi_box):
    before = (pi_box.app / ".env").read_bytes()
    (pi_box.tmp / "sick").touch()
    code, out, _ = pi_box(stdin=PASSWORD_HASH + "\n")
    assert code == 1 and out.strip().endswith("CODE_EDIT_FAILED")
    assert (pi_box.app / ".env").read_bytes() == before
    assert not (pi_box.tmp / "units/ptc-smartvoice-master.service.d").exists() and not (pi_box.tmp / "lib").exists()


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_undo_leaves_the_live_file_alone_when_its_backup_is_a_damaged_backup(site, damage):
    site.store.prepare()
    version = site.store.publish({"app/a.py": b"x = 2\n", "app/b.sh": b"new\n"}, "n", "admin", "publish", True)["id"]
    saved = site.store.versions_dir / version / "before/app/a.py"
    saved.unlink() if damage == "missing" else saved.write_bytes(b"garbage")
    site.store.undo(version, "ทดสอบ")
    assert site.live("app/a.py") == b"x = 2\n"
    assert site.live("app/b.sh") == b"echo hi\r\necho there\r\n"
    undone = site.store.version(version)
    assert undone["status"] == "rolled_back" and "คืนไฟล์ไม่ได้ 1" in undone["reason"]


def test_broken_unlock_file_only_locks_the_page(site, web):
    (site.settings.data_dir / "unlocks.json").write_text('{"a": 1, "b": {"used": "x"}}')
    assert web.get("/api/code/state").json()["unlocked"] is False
    assert web.post("/api/code/unlock", json={"password": PASSWORD}).status_code == 200
