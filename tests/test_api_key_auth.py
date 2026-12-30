from fastapi.testclient import TestClient
from app.api import main as api_main


def test_external_requires_key_or_login_and_rate_limits(monkeypatch):
    monkeypatch.setenv("PA_API_KEY", "test-key-123")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "Ptc@2026!")
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret")
    api_main.login_rate_limiter.clear()

    client = TestClient(api_main.app)

    r_root = client.get("/", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r_root.status_code == 200
    assert "no-store" in r_root.headers.get("cache-control", "").lower()
    assert "cookie" in r_root.headers.get("vary", "").lower()

    r_landing = client.get("/landing", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r_landing.status_code == 200

    r_login_page = client.get("/login", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r_login_page.status_code == 200

    r_pub = client.get("/api/public/overview", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r_pub.status_code == 200
    pub_data = r_pub.json()
    assert "school_name" in pub_data
    assert "system_state" in pub_data
    assert "upcoming_count" in pub_data
    assert "server_time" in pub_data

    assert client.get("/api/remote/summary", headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 401
    assert client.get("/api/remote/summary", headers={"X-Forwarded-For": "203.0.113.10", "X-API-Key": "wrong"}).status_code == 401

    r_ok = client.get("/api/remote/summary", headers={"X-Forwarded-For": "203.0.113.10", "X-API-Key": "test-key-123"})
    assert r_ok.status_code == 200
    summary = r_ok.json()
    for field in ("state", "relay_active", "master_pause", "online_nodes", "total_nodes", "upcoming_count", "timestamp"):
        assert field in summary

    r_login = client.post("/api/auth/login", json={"username": "admin", "password": "Ptc@2026!"})
    assert r_login.status_code == 200
    assert "pa_session" in r_login.cookies
    assert "httponly" in r_login.headers.get("set-cookie", "").lower()

    r_me = client.get("/api/auth/me", headers={"X-Forwarded-For": "203.0.113.10"})
    assert r_me.status_code == 200
    assert r_me.json()["authenticated"] is True
    assert r_me.json()["username"] == "admin"

    assert client.get("/api/remote/summary", headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 200

    r_logout = client.post("/api/auth/logout")
    assert r_logout.status_code == 200

    bad_client = TestClient(api_main.app)
    for attempt in range(5):
        r_fail = bad_client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert r_fail.status_code == (429 if attempt == 4 else 401)
    r_locked = bad_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "Ptc@2026!"},
        headers={"X-Forwarded-For": "198.51.100.7"},
    )
    assert r_locked.status_code == 429


def test_local_dev_mode_remains_open_without_admin_password(monkeypatch, tmp_path):
    monkeypatch.setattr(api_main.config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("PA_API_KEY", raising=False)
    client = TestClient(api_main.app)
    assert client.get("/api/remote/summary").status_code == 200


def test_rate_limiter_prunes_expired_and_caps_max_tracked_ips():
    limiter = api_main.security.LoginRateLimiter(max_attempts=5, lockout_seconds=60, max_tracked_ips=10)
    for i in range(25):
        limiter.record_failure(f"198.51.100.{i}", now=100.0 + i)
    assert limiter.tracked_count() <= 10

    limiter.record_failure("203.0.113.1", now=200.0)
    assert limiter.is_locked("203.0.113.1", now=200.0)[0] is False
    limiter.record_failure("203.0.113.2", now=400.0)
    assert limiter.tracked_count() == 1


def test_external_api_key_full_control_endpoints_and_winerror_10054_handler(monkeypatch):
    monkeypatch.setenv("PA_API_KEY", "ext-secret-key")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "Ptc@2026!")
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret")

    client = TestClient(api_main.app)
    ext_headers = {"X-Forwarded-For": "203.0.113.44"}
    authed_headers = {"X-Forwarded-For": "203.0.113.44", "X-API-Key": "ext-secret-key"}

    for path in ("/api/init", "/api/presets", "/api/schedules", "/api/nodes", "/api/remote/summary"):
        assert client.get(path, headers=ext_headers).status_code == 401
        assert client.get(path, headers=authed_headers).status_code == 200

    forwarded = []

    class _FakeLoop:
        def __init__(self):
            self._handler = None

        def get_exception_handler(self):
            return self._handler

        def set_exception_handler(self, handler):
            self._handler = handler

        def default_exception_handler(self, context):
            forwarded.append(context)

    loop = _FakeLoop()
    api_main._install_windows_proactor_exception_handler(loop)

    benign_err = ConnectionResetError("forcibly closed")
    benign_err.winerror = 10054
    loop._handler(
        loop,
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
            "exception": benign_err,
        },
    )
    assert forwarded == []

    real_err = RuntimeError("unexpected failure")
    loop._handler(loop, {"message": "real error", "exception": real_err})
    assert len(forwarded) == 1
    assert forwarded[0]["exception"] is real_err


def test_removed_apps_script_dashboard_endpoint_is_gone(monkeypatch):
    monkeypatch.setenv("PA_API_KEY", "ext-secret-key")
    client = TestClient(api_main.app)
    res = client.get(
        "/api/gas/dashboard-html",
        headers={"X-Forwarded-For": "203.0.113.44", "X-API-Key": "ext-secret-key"},
    )
    assert res.status_code == 404
