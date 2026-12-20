# === test_devices.py ===
from datetime import datetime, timedelta, timezone
from features.telemetry.service import normalize_telemetry
from features.telemetry.repository import insert_telemetry
from features.telemetry.schemas import TelemetryInput


def test_create_and_read_telemetry(client) -> None:
    payload = {
        "device_id": "SMARTPOT-EDGE-01",
        "architecture": "edge",
        "observed_at": "2026-12-17T09:00:00Z",
        "soil_pct": 42.5,
    }

    insert_telemetry(normalize_telemetry(TelemetryInput(**payload)))

    response = client.get(
        "/api/v1/devices/1/latest"
    )
    assert response.status_code == 200
    assert response.json()["device_id"] == "SMARTPOT-EDGE-01"
    assert response.json()["soil_pct"] == 42.5

def test_unknown_device_returns_404(client) -> None:
    response = client.get(
        "/api/v1/devices/999/latest"
    )

    assert response.status_code == 404

def test_telemetry_history_limit(client) -> None:
    for hour in range(8, 11):
        payload = {
            "device_id": "SMARTPOT-EDGE-01",
            "architecture": "edge",
            "observed_at": f"2026-12-17T{hour:02d}:00:00Z",
            "soil_pct": 40 + hour,
        }

        insert_telemetry(normalize_telemetry(TelemetryInput(**payload)))

    response = client.get(
        "/api/v1/devices/1/telemetry",
        params={"limit": 2},
    )

    assert response.status_code == 200

    readings = response.json()

    assert len(readings) == 2
    assert readings[0]["soil_pct"] == 50
    assert readings[1]["soil_pct"] == 49

def test_telemetry_history_time_range(client) -> None:
    for hour in range(8, 12):
        payload = {
            "device_id": "SMARTPOT-EDGE-01",
            "architecture": "edge",
            "observed_at": f"2026-12-17T{hour:02d}:00:00Z",
            "soil_pct": 40 + hour,
        }

        insert_telemetry(normalize_telemetry(TelemetryInput(**payload)))

    response = client.get(
        "/api/v1/devices/1/telemetry",
        params={
            "start": "2026-12-17T09:00:00Z",
            "end": "2026-12-17T10:00:00Z",
        },
    )

    assert response.status_code == 200

    readings = response.json()

    assert len(readings) == 2
    assert readings[0]["soil_pct"] == 50
    assert readings[1]["soil_pct"] == 49

def test_history_rejects_reversed_time_range(client) -> None:
    response = client.get(
        "/api/v1/devices/1/telemetry",
        params={
            "start": "2026-12-17T11:00:00Z",
            "end": "2026-12-17T09:00:00Z",
        },
    )

    assert response.status_code == 422

def test_history_rejects_invalid_limit(client) -> None:
    for limit in [0, -1, 501]:
        response = client.get(
            "/api/v1/devices/1/telemetry",
            params={"limit": limit},
        )

        assert response.status_code == 422

def test_history_rejects_invalid_datetime(client) -> None:
    response = client.get(
        "/api/v1/devices/1/telemetry",
        params={"start": "bukan-tanggal"},
    )

    assert response.status_code == 422

def test_map_esp32_telemetry():
    from features.telemetry.schemas import Esp32Telemetry
    from features.telemetry.service import map_esp32_telemetry

    payload = Esp32Telemetry.model_validate({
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
        "history": {"lag1": 16.5, "lag2": 16.4, "lag3": 16.2},
        "decision": {"threshold_pct": 30, "interval_minutes": 30},
        "diagnostics": {
            "wifi_rssi": -55,
            "sd_card_ok": True,
            "free_heap_bytes": 180000,
        },
    })

    reading = map_esp32_telemetry(
        payload,
        architecture="cloud",
        device_timezone="Asia/Jakarta",
    )

    assert reading.device_id == "SMARTPOT-CLOUD-01"
    assert reading.architecture == "cloud"
    assert reading.soil_pct == 16.52
    assert reading.observed_at.utcoffset().total_seconds() == 25200


# === test_device_diagnostics_api.py ===
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from auth_helpers import sign_in

from core.config import settings
from core.database import connect_db
from main import app
from features.telemetry.repository import insert_telemetry
from core.mqtt import on_message


@pytest.fixture
def device_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "devices.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    with TestClient(app) as client:
        sign_in(client)
        yield client


def add_reading(board, number, observed, received, inference=None):
    name = "EDGE" if board == 1 else "CLOUD"
    device = f"SMARTPOT-{name}-01"
    architecture = name.lower()
    payload = {
        "diagnostics": {"wifi_rssi": 0, "free_heap_bytes": 0, "sd_card_ok": False},
        "decision": {"interval_minutes": 30},
        "firmware_version": "test_v1",
    }
    if inference is not None:
        payload["inference"] = inference
    insert_telemetry(
        {"device_id": device, "architecture": architecture, "observed_at": observed,
         "received_at": received, "soil_pct": 0, "temp_c": None, "humidity_pct": 0, "light_lux": 0},
        topic=f"smart_pot/{architecture}/telemetry",
        payload_json=json.dumps(payload), message_id=f"{name}-{number}", pump_status=0,
    )


def test_board_identity_empty_and_late_readings(device_client):
    client = device_client
    devices = client.get("/api/v1/devices").json()
    assert [(d["board_id"], d["device_id"], d["label"], d["architecture"]) for d in devices] == [
        (1, "SMARTPOT-EDGE-01", "Edge", "edge"),
        (2, "SMARTPOT-CLOUD-01", "Cloud", "cloud"),
    ]
    assert all(d["last_received_at"] is None for d in devices)
    for board in (1, 2):
        diag = client.get(f"/api/v1/devices/{board}/diagnostics").json()
        assert diag["reading"] is None and diag["last_inference"] is None
        assert diag["diagnostic_received_at"] is None
        assert client.get(f"/api/v1/devices/{board}/latest").status_code == 404
    for suffix in ("latest", "diagnostics", "events", "telemetry"):
        assert client.get(f"/api/v1/devices/999/{suffix}").status_code == 404

    add_reading(1, 1, "2026-12-18T02:00:00+00:00", "2026-12-18T02:01:00+00:00")
    add_reading(1, 2, "2026-12-18T01:00:00+00:00", "2026-12-18T03:00:00+00:00")
    add_reading(1, 3, "2026-12-18T02:00:00+00:00", "2026-12-18T03:01:00+00:00")
    diag = client.get("/api/v1/devices/1/diagnostics").json()
    assert diag["reading"]["observed_at"] == "2026-12-18T02:00:00+00:00"
    assert diag["reading"]["received_at"] == "2026-12-18T03:01:00+00:00"
    assert diag["last_received_at"] == diag["diagnostic_received_at"] == "2026-12-18T03:01:00+00:00"
    assert (diag["wifi_rssi"], diag["free_heap_bytes"], diag["sd_card_ok"]) == (0, 0, False)
    assert (diag["reading"]["soil_pct"], diag["reading"]["temp_c"], diag["reading"]["humidity_pct"],
            diag["reading"]["light_lux"]) == (0, None, 0, 0)
    assert diag["interval_minutes"] == 30 and diag["firmware_version"] == "test_v1"
    assert client.get("/api/v1/devices").json()[0]["last_received_at"] == diag["last_received_at"]
    assert client.get("/api/v1/devices/2/diagnostics").json()["reading"] is None


def test_mismatched_topic_cannot_update_board_activity(device_client):
    payload = {"device_id": "SMARTPOT-CLOUD-01", "timestamp": "2026-12-18 09:00:00",
               "data": {"soil_moisture_pct": 42}, "pump": {"status": 0}, "history": {},
               "decision": {"threshold_pct": 50, "interval_minutes": 30},
               "diagnostics": {"wifi_rssi": -50, "sd_card_ok": False, "free_heap_bytes": 1000}}
    on_message(None, None, SimpleNamespace(topic="smart_pot/edge/telemetry",
                                          payload=json.dumps(payload).encode()))
    assert all(d["last_received_at"] is None for d in device_client.get("/api/v1/devices").json())


def test_last_inference_survives_many_telemetry_rows(device_client):
    start = datetime(2026, 12, 18, tzinfo=timezone.utc)
    for board in (1, 2):
        inference = {"status": "ok", "model_id": f"model{board}", "estimation_pct": board * 10,
                     "inference_us": 0, "response_us": 0}
        for n in range(26):
            stamp = (start + timedelta(minutes=n)).isoformat()
            add_reading(board, n, stamp, stamp, inference if n == 0 else {"status": "skipped", "model_id": "test"})
        diag = device_client.get(f"/api/v1/devices/{board}/diagnostics").json()
        assert diag["last_inference"]["model_id"] == f"model{board}"
        assert diag["last_inference"]["estimation_pct"] == board * 10
        assert diag["last_inference"]["received_at"] == start.isoformat()
        assert diag["last_inference"]["inference_us"] == 0
        assert diag["reading"]["estimation_pct"] is None
        assert device_client.get(f"/api/v1/devices/{board}/latest").json()["estimation_pct"] is None


def test_latest_estimate_belongs_to_observation(device_client):
    stamp = "2026-12-18T00:00:00+00:00"
    add_reading(1, 1, stamp, stamp, {"status": "ok", "model_id": "edge", "estimation_pct": 0})
    assert device_client.get("/api/v1/devices/1/latest").json()["estimation_pct"] == 0
    assert device_client.get("/api/v1/devices/1/diagnostics").json()["reading"]["estimation_pct"] == 0


def test_diagnostics_keep_their_own_timestamp_when_payload_missing(device_client):
    first = "2026-12-18T00:00:00+00:00"
    later = "2026-12-18T01:00:00+00:00"
    add_reading(1, 1, first, first)
    insert_telemetry({"device_id": "SMARTPOT-EDGE-01", "architecture": "edge",
                      "observed_at": later, "received_at": later, "soil_pct": 1,
                      "temp_c": None, "humidity_pct": None, "light_lux": None})
    diag = device_client.get("/api/v1/devices/1/diagnostics").json()
    assert diag["last_received_at"] == later
    assert diag["diagnostic_received_at"] == first
    assert diag["wifi_rssi"] == 0 and diag["sd_card_ok"] is False


def test_session_and_routine_inference_are_scoped_to_board(device_client):
    stamp = "2026-12-18T00:00:00+00:00"
    later = "2026-12-18T01:00:00+00:00"
    add_reading(1, 1, stamp, stamp, {"status": "ok", "model_id": "edge", "estimation_pct": 12})
    add_reading(2, 1, stamp, stamp, {"status": "ok", "model_id": "cloud", "estimation_pct": 23})
    with closing(connect_db()) as db, db:
        db.execute("INSERT INTO runs VALUES (?, 'quick_snapshot', 'lan', ?, 'completed', ?)",
                   ("run1", later, json.dumps({"targets": {"edge": {"model_id": "session-edge"}}})))
        db.execute("""INSERT INTO results
            (run_id,board_id,attempt_no,architecture,lag1,lag2,lag3,pump_lag1,temp_c,
             humidity_pct,light_lux,hour_sin,hour_cos,estimation_pct,status)
            VALUES ('run1',1,1,'edge',1,1,1,1,1,1,1,1,1,42,'ok')""")
    edge = device_client.get("/api/v1/devices/1/diagnostics").json()
    cloud = device_client.get("/api/v1/devices/2/diagnostics").json()
    assert edge["last_inference"]["run_id"] == "run1"
    assert edge["last_inference"]["estimation_pct"] == 42
    assert edge["reading"]["estimation_pct"] == 12
    assert cloud["last_inference"]["model_id"] == "cloud"
    assert edge["last_inference"]["received_at"] is None
    assert edge["last_inference"]["event_at"] == later
    assert edge["last_inference"]["time_source"] == "run_created_at"

    newest = "2026-12-18T02:00:00+00:00"
    add_reading(1, 2, newest, newest, {"status": "timeout", "model_id": "edge", "reason": "timeout"})
    assert device_client.get("/api/v1/devices/1/diagnostics").json()["last_inference"]["status"] == "timeout"
