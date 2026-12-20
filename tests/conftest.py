import pytest
from fastapi.testclient import TestClient

from main import app
from core.config import settings
from auth_helpers import TEST_ADMIN, TEST_HASH, sign_in


@pytest.fixture(autouse=True)
def admin_config(monkeypatch):
    monkeypatch.setattr(settings, "admin_username", TEST_ADMIN["username"])
    monkeypatch.setattr(settings, "admin_password_hash", TEST_HASH)
    monkeypatch.setattr(settings, "cors_origins", ["https://testserver"])


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_path", tmp_path / "test.sqlite3"
    )
    monkeypatch.setattr(settings, "mqtt_enabled", False)

    with TestClient(app) as test_client:
        sign_in(test_client)
        yield test_client
