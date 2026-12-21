# === test_health.py ===
from fastapi.testclient import TestClient

from threading import Event
from types import SimpleNamespace
from core.config import settings


def test_health_returns_ok(client) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_requires_mqtt_subscription(client, monkeypatch) -> None:
    subscriptions_ready = Event()

    state = SimpleNamespace(
        subscriptions_ready=subscriptions_ready,
    )

    mqtt_client = SimpleNamespace(
        is_connected=lambda: True,
        user_data_get=lambda: state,
    )

    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setattr(client.app.state, "mqtt_client", mqtt_client)

    response = client.get("/ready")
    assert response.status_code == 503

    subscriptions_ready.set()

    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["mqtt"] == "subscribed"


def test_readiness_returns_503_when_mqtt_disconnected(
    client, monkeypatch
) -> None:
    mqtt_client = SimpleNamespace(
        is_connected=lambda: False,
    )

    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setattr(client.app.state, "mqtt_client", mqtt_client)

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == "MQTT belum terhubung"


# === test_candidate_readiness.py ===
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from auth_helpers import sign_in

from core.config import settings
from core.database import SchemaError, connect_db, init_db
from main import app
from core.mqtt import MqttState, on_connect, on_disconnect, on_subscribe


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "candidate.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    return tmp_path


def test_candidate_schema_and_restart(candidate):
    init_db()
    init_db()
    with closing(connect_db(existing=True)) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert "telemetry_history" in {r[1] for r in db.execute("PRAGMA index_list(telemetry)")}
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert tables == {"boards", "telemetry", "runs", "results"}
        for view in ("replay_data", "benchmark_performance"):
            assert db.execute(f"SELECT * FROM {view}").fetchall() == []
        assert db.execute("SELECT json_valid('{}')").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO telemetry(board_id, observed_at, received_at) "
                       "VALUES (999, 'a', 'b')")
        db.rollback()
        db.execute("INSERT INTO boards VALUES (999, 'Test', 'edge')")
        db.rollback()
        assert db.execute("SELECT count(*) FROM boards").fetchone() == (2,)


def test_schema_mismatch_does_not_initialize(candidate, monkeypatch):
    init_db()
    with closing(connect_db()) as db:
        db.execute("DROP VIEW replay_data")
    with pytest.raises(SchemaError):
        init_db()


def test_readiness_checks_schema_and_mqtt(candidate, monkeypatch):
    with TestClient(app) as client:
        sign_in(client)
        assert client.get("/ready").json()["database"] == "ok"
        assert len(client.get("/api/v1/devices").json()) == 2
        state = MqttState(model=object())
        connected = True
        broker = SimpleNamespace(is_connected=lambda: connected, user_data_get=lambda: state)
        monkeypatch.setattr(settings, "mqtt_enabled", True)
        monkeypatch.setattr(app.state, "mqtt_client", broker)
        ids = iter([1, 2, 3, 4, 5, 6])
        subscriber = SimpleNamespace(subscribe=lambda topic, qos: (0, next(ids)))
        success = SimpleNamespace(is_failure=False)
        denied = SimpleNamespace(is_failure=True)
        on_connect(subscriber, state, None, success, None)
        on_subscribe(subscriber, state, 1, [success], None)
        on_subscribe(subscriber, state, 2, [denied], None)
        on_subscribe(subscriber, state, 3, [success], None)
        assert client.get("/ready").status_code == 503
        on_disconnect(subscriber, state, None, success, None)
        on_connect(subscriber, state, None, success, None)
        for mid in (4, 5, 6):
            on_subscribe(subscriber, state, mid, [success], None)
        assert client.get("/ready").json()["mqtt"] == "subscribed"
        connected = False
        assert client.get("/ready").status_code == 503
        monkeypatch.setattr(settings, "mqtt_enabled", False)
        with closing(connect_db()) as db:
            db.execute("DROP VIEW replay_data")
        assert client.get("/ready").status_code == 503
        assert client.get("/health").status_code == 200


# === test_board_registry_and_legacy_schema.py ===
import sqlite3
from contextlib import closing

import pytest

from core.board_registry import load_registry
from core.config import settings
from core.database import SchemaError, init_db


def test_rejects_incompatible_schema(tmp_path, monkeypatch):
    path = tmp_path / "incompatible.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE telemetry(id INTEGER PRIMARY KEY, device_id TEXT,
            architecture TEXT, observed_at TEXT, received_at TEXT, soil_pct REAL,
            temp_c REAL, humidity_pct REAL, light_lux REAL)""")
    monkeypatch.setattr(settings, "database_path", path)
    with pytest.raises(SchemaError):
        init_db()


def test_registry_rejects_wrong_identity_role_and_topic():
    registry = load_registry()
    assert registry.resolve("SMARTPOT-EDGE-01").board_id == 1
    with pytest.raises(ValueError):
        registry.resolve("unknown")
    with pytest.raises(ValueError):
        registry.resolve("SMARTPOT-EDGE-01", architecture="cloud")
    with pytest.raises(ValueError):
        registry.resolve("SMARTPOT-EDGE-01", topic="smart_pot/cloud/telemetry")
