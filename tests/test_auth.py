from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from auth_helpers import TEST_ADMIN
from core import auth
from core.config import settings
from main import app

ORIGIN = "https://testserver"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    monkeypatch.setattr(settings, "development", False)
    monkeypatch.setattr("main.ModelService", lambda path: SimpleNamespace())
    return TestClient(app, base_url=ORIGIN)


def test_configuration_required(server, monkeypatch):
    for bad in ("", "invalid", "$argon2id$broken"):
        monkeypatch.setattr(settings, "admin_password_hash", SecretStr(bad))
        with pytest.raises(RuntimeError, match="setup_admin"):
            with server:
                pytest.fail("Startup tanpa admin")


def test_access_and_logout(server):
    with server as client:
        client.headers["Origin"] = ORIGIN
        assert client.get("/health").json() == {"status": "ok"}
        for path in [ME, "/ready", "/api/v1/devices", "/api/v1/telemetry",
                     "/api/v1/telemetry.csv", "/api/v1/sessions",
                     *[f"/api/v1/sessions/sample/export/{fmt}" for fmt in
                       ("manifest", "benchmark_performance", "replay_data", "quick_snapshot_data")]]:
            assert client.get(path).status_code == 401, path
        for path in [LOGOUT, "/api/v1/sessions", "/api/v1/sessions/run/stop"]:
            assert client.post(path, json={}).status_code == 401
        response = client.post(LOGIN, json=TEST_ADMIN)
        assert response.json() == {"username": TEST_ADMIN["username"]}
        assert response.headers["cache-control"] == "no-store"
        for flag in ("httponly", "secure", "samesite=strict", "max-age=28800", "path=/"):
            assert flag in response.headers["set-cookie"].lower()
        first = client.cookies[auth.SESSION_COOKIE_NAME]
        assert client.post(LOGIN, json=TEST_ADMIN).status_code == 200
        second = client.cookies[auth.SESSION_COOKIE_NAME]
        assert first != second
        assert client.get(ME).status_code == 200
        assert client.get("/api/v1/devices").status_code == 200
        assert client.post(LOGOUT).status_code == 204
        assert auth.SESSION_COOKIE_NAME not in client.cookies
        for token in (first, second):
            assert client.get(ME, headers={"Cookie": f"{auth.SESSION_COOKIE_NAME}={token}"}).status_code == 401


def test_origin_and_throttle(server, monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(auth, "monotonic", lambda: clock.now)
    with server as client:
        for origin in (None, "null", "https://testserver.example.org"):
            for path in (LOGIN, LOGOUT, "/api/v1/sessions", "/api/v1/sessions/run/stop"):
                assert client.post(path, headers={"Origin": origin} if origin else {}).status_code == 403
        client.headers["Origin"] = ORIGIN
        bad = client.post(LOGIN, json={"password": "never-echo"})
        assert bad.status_code == 422 and "never-echo" not in bad.text
        errors = []
        for n in range(5):
            body = dict(TEST_ADMIN, **({"username": "other"} if n else {"password": "wrong"}))
            response = client.post(LOGIN, json=body)
            assert response.status_code == 401
            errors.append(response.text)
        assert len(set(errors)) == 1
        locked = client.post(LOGIN, json=TEST_ADMIN)
        assert locked.status_code == 429 and locked.headers["retry-after"] == "900"
        clock.now += 900
        assert client.post(LOGIN, json=TEST_ADMIN).status_code == 200
        clock.now += auth.SESSION_SECONDS - 1
        assert client.get(ME).status_code == 200
        clock.now += 1
        assert client.get(ME).status_code == 401


def test_restart_and_local_cookie(server, monkeypatch):
    monkeypatch.setattr(settings, "development", True)
    with server as client:
        response = client.post(LOGIN, json=TEST_ADMIN, headers={"Origin": "http://localhost:3000"})
        assert "secure" not in response.headers["set-cookie"].lower()
        assert client.get(ME).status_code == 200
    with server as client:
        assert client.get(ME).status_code == 401
