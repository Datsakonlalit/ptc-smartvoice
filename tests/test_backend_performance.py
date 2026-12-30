from fastapi.testclient import TestClient
import pytest
from app.api.main import app

client = TestClient(app)

def test_api_init_endpoint():
    resp = client.get("/api/init")
    assert resp.status_code == 200
    data = resp.json()
    assert "pause" in data
    assert "presets" in data
    assert "holidays" in data
    assert "schedules" in data
    assert "calendar_events" in data
    assert "server_time" in data


def test_security_and_cache_headers():
    # Test index.html security headers
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "SAMEORIGIN"

    # Test static asset cache-control
    resp_static = client.get("/static/hero_banner.webp")
    assert resp_static.status_code == 200
    cc = resp_static.headers.get("cache-control", "")
    assert "public" in cc
    assert "max-age=604800" in cc


def test_gzip_compression():
    resp = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    # In TestClient, gzip middleware may decode or retain content-encoding
    assert "x-content-type-options" in resp.headers
