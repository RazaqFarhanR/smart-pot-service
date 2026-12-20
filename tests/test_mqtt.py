# === test_mqtt.py ===
import json

from types import SimpleNamespace
from contextlib import closing
from core.database import connect_db
from core.mqtt import on_message


def test_mqtt_stores_telemetry(client) -> None:
    payload = {
        "device_id": "SMARTPOT-CLOUD-01",
        "timestamp": "2026-12-18 08:33:21",
        "data": {
            "soil_moisture_pct": 16.52,
            "soil_moisture_raw": 2400,
            "temp_c": 27.3,
            "humidity_pct": 88.0,
            "light_lux": 120.5,
        },
        "pump": {"status": 0},
        "history": {"lag1": 16.5, "lag2": None, "lag3": None},
        "decision": {"threshold_pct": 30, "interval_minutes": 30},
        "diagnostics": {
            "wifi_rssi": -55,
            "sd_card_ok": True,
            "free_heap_bytes": 180000,
        },
    }

    message = SimpleNamespace(
        topic="smart_pot/cloud/telemetry",
        payload=json.dumps(payload).encode("utf-8"),
    )

    on_message(None, None, message)

    response = client.get(
        "/api/v1/devices/2/latest"
    )

    assert response.status_code == 200
    assert response.json()["architecture"] == "cloud"
    assert response.json()["soil_pct"] == 16.52
    assert response.json()["temp_c"] == 27.3

    telemetry_id = response.json()["id"]

    with closing(connect_db()) as connection:
        saved = connection.execute(
            """
            SELECT payload_json
            FROM telemetry
            WHERE id = ?
            """,
            (telemetry_id,),
        ).fetchone()

    assert saved is not None
    assert json.loads(saved[0]) == payload

def test_mqtt_rejects_invalid_json(client) -> None:
    message = SimpleNamespace(
        topic="smart_pot/cloud/telemetry",
        payload=b"{invalid-json",
    )

    on_message(None, None, message)

    response = client.get("/api/v1/devices")

    assert response.status_code == 200
    assert len(response.json()) == 2
    assert all(d["last_received_at"] is None for d in response.json())

def test_mqtt_rejects_mismatched_device_id(client, caplog) -> None:
    payload = {
        "device_id": "SMARTPOT-EDGE-01",
        "timestamp": "2026-12-18 09:19:33",
        "data": {
            "soil_moisture_pct": 14.27,
        },
        "pump": {"status": 0},
        "history": {},
        "decision": {"threshold_pct": 50, "interval_minutes": 30},
        "diagnostics": {
            "wifi_rssi": -46,
            "sd_card_ok": False,
            "free_heap_bytes": 258732,
        },
    }

    message = SimpleNamespace(
        topic="smart_pot/cloud/telemetry",
        payload=json.dumps(payload).encode("utf-8"),
    )

    on_message(None, None, message)

    response = client.get("/api/v1/devices")

    assert response.status_code == 200
    assert len(response.json()) == 2
    assert all(d["last_received_at"] is None for d in response.json())
    assert "Identitas perangkat tidak sesuai topik" in caplog.text


def test_mqtt_deduplicates_message(client) -> None:
    payload = {
        "message_id": "SMARTPOT-CLOUD-01:boot-82:104",
        "device_id": "SMARTPOT-CLOUD-01",
        "timestamp": "2026-12-18 09:19:33",
        "data": {
            "soil_moisture_pct": 14.27,
            "temp_c": 27.7,
            "humidity_pct": 86.0,
            "light_lux": 5,
        },
        "pump": {"status": 0},
        "history": {},
        "decision": {"threshold_pct": 50, "interval_minutes": 30},
        "diagnostics": {
            "wifi_rssi": -46,
            "sd_card_ok": False,
            "free_heap_bytes": 258732,
        },
    }

    message = SimpleNamespace(
        topic="smart_pot/cloud/telemetry",
        payload=json.dumps(payload).encode("utf-8"),
    )

    on_message(None, None, message)
    on_message(None, None, message)

    response = client.get(
        "/api/v1/devices/2/telemetry"
    )

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["soil_pct"] == 14.27

    payload["data"]["soil_moisture_pct"] = 99.0
    conflicting_message = SimpleNamespace(
        topic=message.topic, payload=json.dumps(payload).encode("utf-8"),
    )
    on_message(None, None, conflicting_message)
    response = client.get("/api/v1/devices/2/telemetry")
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["soil_pct"] == 14.27


def test_message_id_is_scoped_to_board(client) -> None:
    for name in ("edge", "cloud"):
        payload = {
            "message_id": "same-id", "device_id": f"SMARTPOT-{name.upper()}-01",
            "timestamp": "2026-12-18 09:19:33",
            "data": {"soil_moisture_pct": 0},
            "pump": {"status": 0}, "history": {},
            "decision": {"threshold_pct": 50, "interval_minutes": 30},
            "diagnostics": {"wifi_rssi": -46, "sd_card_ok": False, "free_heap_bytes": 1000},
        }
        message = SimpleNamespace(topic=f"smart_pot/{name}/telemetry",
                                  payload=json.dumps(payload).encode())
        on_message(None, None, message)
        on_message(None, None, message)
    with closing(connect_db()) as db:
        assert db.execute("SELECT count(*) FROM telemetry").fetchone() == (2,)


# === test_mqtt_state.py ===
from types import SimpleNamespace

from core.mqtt import MqttState, on_connect, on_disconnect, on_subscribe


def test_subscription_requires_all_acks_and_reconnect():
    state = MqttState(model=object())
    ids = iter([1, 2, 3, 4, 5, 6])
    client = SimpleNamespace(subscribe=lambda topic, qos: (0, next(ids)))
    success = SimpleNamespace(is_failure=False)
    failure = SimpleNamespace(is_failure=True)
    on_connect(client, state, None, success, None)
    on_subscribe(client, state, 1, [success], None)
    assert not state.subscriptions_ready.is_set()
    on_subscribe(client, state, 2, [failure], None)
    on_subscribe(client, state, 3, [success], None)
    assert not state.subscriptions_ready.is_set()
    on_disconnect(client, state, None, success, None)
    on_connect(client, state, None, success, None)
    on_subscribe(client, state, 4, [success], None)
    on_subscribe(client, state, 5, [success], None)
    on_subscribe(client, state, 6, [success], None)
    assert state.subscriptions_ready.is_set()
    on_disconnect(client, state, None, success, None)
    assert not state.subscriptions_ready.is_set()


def test_readiness_database_failure(client, monkeypatch):
    import sqlite3
    import features.health.router

    def fail(**kwargs):
        raise sqlite3.OperationalError("test")

    monkeypatch.setattr(features.health.router, "connect_db", fail)
    assert client.get("/ready").status_code == 503
    assert client.get("/health").status_code == 200


# === test_collection_api.py ===
import csv
import io
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from core.database import connect_db
from core.mqtt import handle_prediction
from features.telemetry.repository import insert_telemetry


def test_csv_and_gaps(client):
    for time in ("09:00:00", "09:30:00", "10:30:00"):
        insert_telemetry({
            "received_at": f"2026-12-18T{time}+00:00", "temp_c": None, "humidity_pct": None, "light_lux": None,
            "device_id": "SMARTPOT-CLOUD-01", "architecture": "cloud",
            "observed_at": f"2026-12-18T{time}+00:00", "soil_pct": 42,
        })
    path = "/api/v1"
    params = {"start": "2026-12-18T09:00:00Z", "end": "2026-12-18T11:00:00Z"}
    response = client.get(path + "/telemetry.csv", params=params)
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert response.status_code == 200
    assert len(rows) == 3
    assert rows[0]["soil_pct"] == "42.0"
    assert rows[0]["temp_c"] == ""
    empty = client.get(path + "/telemetry.csv", params={
        "start": "2027-01-01T00:00:00Z",
    })
    assert len(list(csv.DictReader(io.StringIO(empty.text)))) == 0
    assert client.get(path + "/telemetry/series", params=params).status_code == 404
    assert client.get(path + "/telemetry.csv", params={"start": "2026-12-18"}).status_code == 422


def test_failed_insert_rolls_back(client):
    with closing(connect_db()) as db:
        db.execute("CREATE TRIGGER reject_raw BEFORE INSERT ON telemetry BEGIN SELECT RAISE(ABORT, 'test'); END")
        db.commit()
    row = {"device_id": "SMARTPOT-CLOUD-01", "architecture": "cloud",
           "observed_at": "2026-12-18T09:00:00+00:00",
           "received_at": "2026-12-18T09:00:01+00:00",
           "soil_pct": 42, "temp_c": None, "humidity_pct": None, "light_lux": None}
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        insert_telemetry(row, topic="smart_pot/cloud/telemetry", payload_json="{}")
    with closing(connect_db()) as db:
        assert db.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0] == 0


@pytest.mark.parametrize("fails", [False, True])
def test_mqtt_prediction_responds(client, fails):
    class Model:
        model_id = "test-model"

        def predict(self, features):
            if fails:
                raise ValueError("test")
            return 42.5

    published = []
    def publish(topic, payload, qos):
        published.append(json.loads(payload))
        return SimpleNamespace(rc=0)

    request = {"device_id": "SMARTPOT-CLOUD-01", "run_id": "run1",
               "cycle_id": 1, "request_id": "req1", "features": [1.0] * 9}
    handle_prediction(SimpleNamespace(publish=publish), Model(),
                      SimpleNamespace(payload=json.dumps(request).encode()))
    assert published[0]["request_id"] == "req1"
    assert published[0]["status"] == ("error" if fails else "ok")


def test_invalid_features_return_identified_error():
    published = []
    def publish(topic, payload, qos):
        published.append(json.loads(payload))
        return SimpleNamespace(rc=0, mid=1)

    request = {"device_id": "cloud", "run_id": "run1", "cycle_id": 1,
               "request_id": "req1", "features": [1.0]}
    handle_prediction(
        SimpleNamespace(publish=publish),
        SimpleNamespace(model_id="test-model"),
        SimpleNamespace(payload=json.dumps(request).encode()),
    )
    assert published[0]["status"] == "error"
    assert published[0]["reason"] == "invalid_request"
    assert published[0]["request_id"] == "req1"
