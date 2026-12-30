"""เพิ่มบอร์ดใหม่ (app/devices), หน้าเว็บแบบแยกไฟล์ (app/web) และคำสั่งระยะไกลของ Pi"""

import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import main
from app.core import config
from app.db import database
from app.devices import catalog, routes
from app.devices.pairing import CODE_TTL_SECONDS, PairingError, PairingStore
from app.services import child_agent_lite as agent_mod
from app.services import node_hub
from app.web.page import build_page, page_signature

FUNNEL_HEADERS = {"x-forwarded-for": "203.0.113.9"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "t.db", raising=False)
    database.init_db(tmp_path / "t.db")
    monkeypatch.setenv("NODE_TOKEN", "test-node-token")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-only-password")
    monkeypatch.setattr(node_hub, "_node_hub_singleton", node_hub.NodeHub())
    monkeypatch.setattr(routes, "pairings", PairingStore())
    routes.claim_limiter.clear()
    main.login_rate_limiter.clear()
    monkeypatch.setattr(main, "_REMOTE_SHARE_CACHE", None)
    monkeypatch.setattr(
        main,
        "_collect_network_remote_share_snapshot",
        lambda: {"lan_ip": "192.168.1.50", "funnel_url": "https://pa.example.ts.net"},
    )
    return TestClient(main.app)


@pytest.fixture
def admin(client):
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-only-password"}).status_code == 200
    return client


def _pair(admin, kind="pi", name="อาคาร 2"):
    res = admin.post("/api/devices/pairings", json={"kind": kind, "name": name})
    assert res.status_code == 200, res.text
    return res.json()


def test_only_a_logged_in_user_can_create_codes(client):
    assert client.post("/api/devices/pairings", json={"kind": "pi", "name": "x"}).status_code == 401


def test_new_board_trades_the_code_for_its_settings_once(admin):
    made = _pair(admin)
    assert made["node_id"] == "pi-zone-1"
    assert "test-node-token" not in json.dumps(made)
    board = TestClient(main.app)  # no login cookie, arrives through the internet address
    body = {"code": f"{made['code'][:4]}-{made['code'][4:].lower()}", "device_id": "AA:BB:CC:00:00:01"}
    got = board.post("/api/devices/claim", json=body, headers=FUNNEL_HEADERS)
    assert got.status_code == 200
    assert got.json()["node_token"] == "test-node-token"
    assert got.json()["node_name"] == "อาคาร 2"
    assert board.post("/api/devices/claim", json=body).status_code == 200, "same board may retry a lost reply"
    other = board.post("/api/devices/claim", json={**body, "device_id": "AA:BB:CC:00:00:02"})
    assert other.status_code == 403


def test_claimed_board_shows_online_and_gets_its_own_id(admin):
    made = _pair(admin, "esp32", "สนาม")
    second = _pair(admin, "esp32", "โรงอาหาร")
    assert (made["node_id"], second["node_id"]) == ("esp32-zone-1", "esp32-zone-2")
    assert admin.get(f"/api/devices/pairings/{made['code']}").json()["state"] == "waiting"
    cfg = admin.post("/api/devices/claim", json={"code": made["code"], "device_id": "AA:BB:CC:00:00:01"}).json()
    assert admin.get(f"/api/devices/pairings/{made['code']}").json()["state"] == "claimed"
    with admin.websocket_connect(f"/ws/node/{cfg['node_id']}", headers={"x-node-token": cfg["node_token"]}) as ws:
        ws.send_json({"event": "register", "name": cfg["node_name"], "app_version": "esp32c3-3.2.0", "fw_version": "3.2.0"})
        assert ws.receive_json()["cmd"] == "time_sync"
        assert admin.get(f"/api/devices/pairings/{made['code']}").json()["state"] == "online"
        node = next(n for n in admin.get("/api/nodes").json()["nodes"] if n["node_id"] == cfg["node_id"])
        assert node["name"] == "สนาม" and node["actions"] == ["self_test", "reboot"]


def test_guessing_codes_gets_locked_out(admin):
    made = _pair(admin)
    for _ in range(10):
        res = admin.post("/api/devices/claim", json={"code": "WRONGXYZ", "device_id": "AA:BB"})
    assert res.status_code == 403
    assert admin.post("/api/devices/claim", json={"code": made["code"], "device_id": "AA:BB"}).status_code == 429


def test_code_expires():
    now = [0.0]
    store = PairingStore(clock=lambda: now[0])
    code = store.create("pi", "pi-zone-1", "x").code
    now[0] = CODE_TTL_SECONDS + 1
    with pytest.raises(PairingError):
        store.claim(code, "dev")


def test_install_commands_cover_lan_and_internet(admin):
    cmds = _pair(admin)["install_commands"]
    assert "http://192.168.1.50:" in cmds["lan"]
    assert "--master https://pa.example.ts.net " in cmds["remote"]


def test_installer_and_agent_are_public_lf_and_hold_no_secret(client):
    for path in ("install.sh", "agent.py"):
        res = client.get(f"/api/devices/{path}", headers=FUNNEL_HEADERS)
        assert res.status_code == 200 and b"\r\n" not in res.content
        assert b"test-node-token" not in res.content


def test_old_pi_agents_are_refused_instead_of_silently_ignored():
    assert not catalog.supports({"app_version": "3.2.0-lite"}, "reboot")
    assert catalog.supports({"app_version": "3.2.0-lite"}, "relay_manual")
    assert catalog.supports({"app_version": "3.2.0-lite", "capabilities": ["reboot"]}, "reboot")
    assert catalog.supports({"app_version": "esp32c3-3.2.0"}, "update_network")


# --- Pi agent -----------------------------------------------------------------

class FakeRelay:
    def __init__(self):
        self.on, self.history = False, []

    def turn_on(self):
        self.on = True
        self.history.append(1)

    def turn_off(self):
        self.on = False
        self.history.append(0)

    def is_on(self):
        return self.on


class FakeAudio:
    def stop_immediately(self):
        pass

    def get_volume(self):
        return 80


@pytest.fixture
def pi(tmp_path):
    env = tmp_path / "child.env"
    env.write_text("RELAY_GPIO_PIN=PA20\nNODE_NAME=old\n", encoding="utf-8")
    return agent_mod.ChildAgentLite(
        node_id="pi-zone-1", node_name="old", master_ws_url="ws://127.0.0.1:9/ws/node/pi-zone-1", node_token="t",
        cache_dir=str(tmp_path / "cache"), relay=FakeRelay(), audio=FakeAudio(), env_file=str(env),
    )


def test_pi_rename_is_saved_without_restart(pi):
    assert pi.handle_command({"cmd": "update_config", "node_name": 'ห้อง "A"', "no_reboot": True})
    saved = Path(pi.env_file).read_text(encoding="utf-8")
    assert 'NODE_NAME="ห้อง \\"A\\""' in saved and "RELAY_GPIO_PIN=PA20" in saved and "NODE_NAME=old" not in saved
    assert not pi._stop_flag.is_set()


def test_pi_keeps_its_settings_when_the_new_master_does_not_answer(pi):
    before = Path(pi.env_file).read_text(encoding="utf-8")
    assert not pi.handle_command({"cmd": "update_config", "master_host": "127.0.0.1", "master_port": 1})
    assert pi._command_error
    assert Path(pi.env_file).read_text(encoding="utf-8") == before and not pi._stop_flag.is_set()


def test_pi_reports_settings_it_cannot_apply(pi):
    assert not pi.handle_command({"cmd": "update_config", "static_ip": "10.0.0.9"})
    assert "static_ip" in pi._command_error


def test_pi_self_test_clicks_relay_and_emergency_stop_wins(pi):
    assert pi.handle_command({"cmd": "self_test"})
    assert pi._relay.on
    pi.handle_command({"cmd": "emergency_stop", "epoch": 1})
    assert not pi._relay.on
    for t in threading.enumerate():
        if t.daemon and t.name.endswith("(_finish)"):
            t.join(3)
    assert pi._relay.history == [1, 0]


def test_raspberry_pi_gpio_offset(tmp_path):
    chip = tmp_path / "gpiochip512"
    chip.mkdir()
    (chip / "label").write_text("pinctrl-bcm2711\n")
    (chip / "base").write_text("512\n")
    assert agent_mod._bcm_gpio_base(str(tmp_path)) == 512
    assert agent_mod._resolve_gpio_num("PA20") == 20


# --- page assembled from parts ------------------------------------------------

def test_page_parts_are_all_used_and_edits_change_the_cache_key(tmp_path):
    static = config.BASE_DIR / "static"
    page = build_page(static / "index.html")
    assert b"#include" not in page
    skeleton = (static / "index.html").read_text(encoding="utf-8")
    for part in (static / "dashboard").rglob("*.*"):
        assert part.relative_to(static).as_posix() in skeleton, f"{part.name} is not included in index.html"

    (tmp_path / "a.css").write_bytes(b"one\n")
    (tmp_path / "index.html").write_bytes(b"<style>\n<!--#include a.css -->\n</style>")
    before = page_signature(tmp_path / "index.html")
    assert build_page(tmp_path / "index.html") == b"<style>\none\n</style>"
    (tmp_path / "a.css").write_bytes(b"longer\n")
    assert page_signature(tmp_path / "index.html") != before
