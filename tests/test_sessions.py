# === test_sessions.py ===
import csv
from io import StringIO
from threading import Event
from types import SimpleNamespace

import pytest
from core.config import settings

from features.sessions.schemas import SessionEvent
from features.sessions.service import receive_event


@pytest.fixture
def ready_mqtt(client, monkeypatch):
    ready = Event()
    ready.set()
    broker = SimpleNamespace(is_connected=lambda: True,
                             user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready))
    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setitem(client.app.state._state, "mqtt_client", broker)


def test_replay_session_lifecycle(client, monkeypatch, ready_mqtt):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 1)
    devices = ["SMARTPOT-EDGE-01", "SMARTPOT-CLOUD-01"]
    response = client.post("/api/v1/sessions", json={"test_type": "replay", "network_type": "lan", "devices": devices})
    assert response.status_code == 201
    run = response.json()["run_id"]
    def send(device, event, **fields):
        return receive_event(SessionEvent(run_id=run, device_id=device, kind="replay",
                                          event=event, **fields), device)
    for device in devices:
        send(device, "ready", expected=1, dataset_id="test-dataset", model_id="test-model", firmware_version="v1")
    assert client.get(f"/api/v1/sessions/{run}").json()["status"] == "running"
    for device in devices:
        fields = dict(ordinal=0, sample_id=0, dataset_id="test-dataset",
                      model_id="test-model", features=[1.0] * 9, status="ok", estimation_pct=42.5)
        assert send(device, "result", **fields)
        assert send(device, "result", **fields)
        send(device, "done")
    detail = client.get(f"/api/v1/sessions/{run}").json()
    assert detail["status"] == "completed"
    assert len(detail["results"]) == 2
    exported = client.get(f"/api/v1/sessions/{run}/export/replay_data")
    assert exported.status_code == 200
    assert f'filename="{run}_replay_data_v1.csv"' in exported.headers["content-disposition"]
    rows = list(csv.DictReader(StringIO(exported.text)))
    assert len(rows) == 2
    assert len(rows[0]) == 18
    assert {row["architecture"] for row in rows} == {"edge", "cloud"}
    assert rows[0]["temp_c"] == "1.0"
    assert rows[0]["hour_cos"] == "1.0"
    performance = client.get(f"/api/v1/sessions/{run}/export/benchmark_performance")
    assert len(next(csv.reader(StringIO(performance.text)))) == 14
    assert detail["test_type"] == "replay"
    assert [r["attempt_no"] for r in detail["results"]] == [1, 1]


def test_quick_session_stop(client, ready_mqtt):
    response = client.post("/api/v1/sessions", json={
        "test_type": "quick_snapshot", "network_type": "lan", "devices": ["SMARTPOT-CLOUD-01"], "attempts": 2,
    })
    run = response.json()["run_id"]
    assert client.get(f"/api/v1/sessions/{run}/export/replay_data").status_code == 422
    assert client.post(f"/api/v1/sessions/{run}/stop").json()["stopped"]
    assert client.get(f"/api/v1/sessions/{run}").json()["status"] == "stopped"


def test_quick_export_normalizes_server_time_and_counts_partial_results(client, ready_mqtt):
    device = "SMARTPOT-CLOUD-01"
    run = client.post("/api/v1/sessions", json={
        "test_type": "quick_snapshot", "devices": [device], "attempts": 3,
        "network_type": "lan",
    }).json()["run_id"]
    base = dict(device_id=device, kind="quick_snapshot", run_id=run, model_id="model", firmware_version="v1")
    receive_event(SessionEvent(**base, event="ready", expected=3), device, server_model_id="model")
    receive_event(SessionEvent(**base, event="result", ordinal=0, status="ok",
                               features=[1] * 9, estimation_pct=42, inference_us=21),
                  device, server_model_id="model")
    receive_event(SessionEvent(**base, event="result", ordinal=1, status="timeout", reason="timeout_10000ms"),
                  device, server_model_id="model")
    client.post(f"/api/v1/sessions/{run}/stop")
    manifest = client.get(f"/api/v1/sessions/{run}/export/manifest").json()
    assert manifest["network_type"] == "lan"
    assert "firmware_builds" not in manifest["config"]
    assert manifest["devices"][device]["firmware_version"] == "v1"
    assert "build_verified" not in manifest["devices"][device]
    report = client.get(f"/api/v1/sessions/{run}/export/benchmark_performance")
    assert len(next(csv.reader(StringIO(report.text)))) == 14
    assert client.get(f"/api/v1/sessions/{run}/export/replay_data").status_code == 422
    assert manifest["devices"][device]["counts"] == {
        "planned": 3, "received": 2, "ok": 1, "failed": 1, "missing": 1,
    }
    exported = client.get(f"/api/v1/sessions/{run}/export/benchmark_performance")
    rows = list(csv.DictReader(StringIO(exported.text)))
    assert len(rows[0]) == 14
    assert rows[0]["inference_us"] == ""
    assert rows[0]["server_inference_us"] == "21"
    assert rows[0]["timing_scope"] == "feature_to_estimate"
    assert rows[1]["failure_reason"] == "timeout_10000ms"
    detail = client.get(f"/api/v1/sessions/{run}").json()
    assert detail["results"][0]["server_inference_us"] == 21


def test_cloud_session_rejects_different_server_model(client, ready_mqtt):
    device = "SMARTPOT-CLOUD-01"
    run = client.post("/api/v1/sessions", json={
        "test_type": "replay", "network_type": "lan", "devices": [device],
    }).json()["run_id"]
    receive_event(SessionEvent(run_id=run, device_id=device, kind="replay",
                               event="ready", expected=1, dataset_id="data", model_id="firmware", firmware_version="v1"),
                  device, server_model_id="server")
    session = client.get(f"/api/v1/sessions/{run}").json()
    assert session["status"] == "failed"
    assert session["reason"] == "server_model_mismatch"

def test_new_replay_uses_active_ids_and_rejects_unknown_id(client, ready_mqtt):
    active = ["SMARTPOT-EDGE-01", "SMARTPOT-CLOUD-01"]
    response = client.post("/api/v1/sessions", json={
        "test_type": "replay", "network_type": "lan", "devices": active,
    })
    assert response.status_code == 201
    run = response.json()["run_id"]
    assert client.get(f"/api/v1/sessions/{run}").json()["config"].get("attempts") is None
    for legacy in ("ESP32S3-REPLAY-EDGE", "ESP32S3-REPLAY-CLOUD"):
        assert client.post("/api/v1/sessions", json={
            "test_type": "replay", "network_type": "lan", "devices": [legacy],
        }).status_code == 422


def test_contract_progress_and_command_config():
    from types import SimpleNamespace
    from features.sessions import contract
    assert contract.command_config("replay", {"attempts": 5, "gap_ms": 100, "timeout_s": 60}) == {
        "gap_ms": 100, "timeout_s": 60,
    }
    assert contract.command_config("quick_snapshot", {"attempts": 5, "gap_ms": 100, "timeout_s": 60})["attempts"] == 5
    assert contract.progress_counts([{"status": "ok"}, {"status": "error"}], 3) == {
        "planned": 3, "received": 2, "ok": 1, "failed": 1, "missing": 1,
    }
    event = SimpleNamespace(kind="replay", ordinal=0, sample_id=0, dataset_id="data", model_id="model")
    contract.validate_result(event, expected=2, dataset_id="data", model_id="model")


def test_c01_schemas_preserve_replay_and_timing_fields():
    from features.predictions.schemas import MqttPredictRequest

    ev = SessionEvent(
        run_id="r1", device_id="SMARTPOT-EDGE-01", kind="replay", event="result",
        ordinal=0, sample_id=0, dataset_id="ds1", model_id="m1",
        features=[0.0] * 9, estimation_pct=50.0, status="ok",
        timing_scope="inference_only", soil_moisture_pct=42.5,
    )
    assert ev.timing_scope == "inference_only"
    assert ev.soil_moisture_pct == 42.5

    replay_req = MqttPredictRequest(
        device_id="SMARTPOT-CLOUD-01", run_id="r1", cycle_id=0, request_id="req-0",
        features=[1.0] * 9, sample_id=0, dataset_id="ds1", model_id="m1",
    )
    assert replay_req.sample_id == 0
    assert replay_req.dataset_id == "ds1"
    assert replay_req.model_id == "m1"

    routine_req = MqttPredictRequest(
        device_id="SMARTPOT-CLOUD-01", run_id="r1", cycle_id=0, request_id="req-1",
        features=[1.0] * 9,
    )
    assert routine_req.sample_id is None
    assert routine_req.dataset_id is None
    assert routine_req.model_id is None


def test_accepts_internet_and_rejects_invalid_network_type_for_new_sessions(client, ready_mqtt):
    res = client.post("/api/v1/sessions", json={
        "test_type": "quick_snapshot", "devices": ["SMARTPOT-EDGE-01"],
        "attempts": 1, "network_type": "internet",
    })
    assert res.status_code == 201

    invalid = client.post("/api/v1/sessions", json={
        "test_type": "quick_snapshot", "devices": ["SMARTPOT-EDGE-01"],
        "attempts": 1, "network_type": "cellular",
    })
    assert invalid.status_code == 422


# === test_replay_deadlines.py ===
"""Regresi sesi dengan jam virtual dan broker pencatat, tanpa papan."""
import csv
import json
from io import StringIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from auth_helpers import sign_in

from core.config import settings
from core.mqtt import publish_prediction
from features.predictions.schemas import MqttPredictResponse
from features.sessions import service
from features.sessions.schemas import SessionEvent
from main import app

EDGE = "SMARTPOT-EDGE-01"
CLOUD = "SMARTPOT-CLOUD-01"
DATASET = "test_csv_108d51e4328c"
BASE = "/api/v1/sessions"
SAMPLES = 192


@pytest.fixture
def pilot(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "database_path", tmp_path / "pilot.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    clock = SimpleNamespace(now=1800000000.0)
    clock.time = lambda: clock.now
    monkeypatch.setattr(service, "time", clock)
    with TestClient(app) as client:
        sign_in(client)
        ready = Event()
        ready.set()
        out = {}
        broker = SimpleNamespace(
            is_connected=lambda: True,
            user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready),
            publish=lambda topic, payload, **kwargs: out.update({topic.split("/")[-2]: json.loads(payload)}),
        )
        monkeypatch.setitem(app.state._state, "mqtt_client", broker)
        monkeypatch.setattr(settings, "mqtt_enabled", True)
        response = client.post(BASE, json={"devices": [EDGE, CLOUD], "network_type": "lan",
                                           "test_type": "replay"})
        assert response.status_code == 201
        run = response.json()["run_id"]

        def commands():
            out.clear()
            service.dispatch_commands(broker)
            return out.copy()

        def send(device, event, **kwargs):
            message = SessionEvent(run_id=run, kind="replay", device_id=device, event=event,
                                   firmware_version="v1", model_id="model", dataset_id=DATASET, **kwargs)
            return service.receive_event(message, device, server_model_id="model")

        yield client, f"{BASE}/{run}", clock, commands, send


def test_full_replay_and_manifest(pilot):
    client, url, clock, commands, send = pilot
    prepared = commands()
    initial = clock.now
    for device in (EDGE, CLOUD):
        assert prepared[device]["action"] == "prepare"
        assert prepared[device]["expires_at"] == initial + 60
        send(device, "ready", expected=SAMPLES)
    for device in (EDGE, CLOUD):
        active = commands()
        assert set(active) == {device}
        command = active[device]
        assert command["action"] == "start"
        assert clock.now < prepared[device]["session_expires_at"]
        assert command["config"]["gap_ms"] == 500
        if device == EDGE:
            edge_deadline = command["session_expires_at"]
        else:
            assert clock.now > prepared[CLOUD]["expires_at"]
        for i in range(SAMPLES):
            if i:
                clock.now += command["config"]["gap_ms"] / 1000
            assert clock.now < command["expires_at"]
            assert send(device, "result", ordinal=i, sample_id=i, features=[1.0]*9,
                        status="ok", estimation_pct=55.0, response_us=100)
        send(device, "done")
    assert clock.now - initial == 191
    assert clock.now < edge_deadline
    assert [c["action"] for c in commands().values()] == ["release", "release"]
    manifest = client.get(url + "/export/manifest").json()
    assert manifest["status"] == "completed"
    assert manifest["dataset_id"] == DATASET
    for fmt in ("replay_data", "benchmark_performance"):
        rows = list(csv.DictReader(StringIO(client.get(url + "/export/" + fmt).text)))
        assert len(rows) == 384
        assert {(r["architecture"], int(r["record_id"])) for r in rows} == {
            (arch, i) for arch in ("edge", "cloud") for i in range(SAMPLES)}


@pytest.mark.parametrize("count", [100, 193])
def test_reject_wrong_count(pilot, count):
    client, url, _, commands, send = pilot
    send(EDGE, "ready", expected=count)
    assert client.get(url).json()["reason"] == "replay_count_mismatch"
    assert all(c["action"] == "stop" for c in commands().values())


def test_inference_response_qos_zero():
    client = Mock()
    client.publish.return_value.rc = 0
    client.publish.return_value.mid = 1
    response = MqttPredictResponse(device_id=CLOUD, run_id="test", cycle_id=1,
                                   request_id="test-r1", status="ok", model_id="model",
                                   estimation_pct=55.0, server_us=100)
    publish_prediction(client, response, None)
    client.publish.assert_called_once_with(settings.mqtt_infer_response_topic, response.model_dump_json(), qos=0)


# === test_session_and_telemetry_exports.py ===
import csv
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import StringIO
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from auth_helpers import sign_in

from core.config import settings
from core.database import connect_db
from main import app
from features.sessions.schemas import SessionEvent
from features.sessions.service import receive_event
from features.telemetry.repository import insert_telemetry


@pytest.fixture
def logger_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "logger.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    with TestClient(app) as client:
        sign_in(client)
        yield client


def add_sample(board: int, index: int) -> None:
    start = datetime(2026, 12, 18, tzinfo=timezone.utc)
    stamp = start + timedelta(minutes=index // 2 + (60 if index >= 300 else 0))
    name = "edge" if board == 1 else "cloud"
    row = {"device_id": f"SMARTPOT-{name.upper()}-01", "architecture": name,
           "observed_at": stamp.isoformat(), "received_at": (stamp + timedelta(seconds=index)).isoformat(),
           "soil_pct": 0 if index % 2 == 0 else 42, "temp_c": None, "humidity_pct": 0, "light_lux": 1}
    insert_telemetry(row, topic=f"smart_pot/{name}/telemetry",
                     payload_json='{"pump":{"status":0}}', message_id=f"msg-{index}", pump_status=0)


def csv_rows(response):
    assert response.status_code == 200
    return list(csv.DictReader(StringIO(response.text)))


def test_logger_snapshot_pagination_series_and_export(logger_client):
    client = logger_client
    path = "/api/v1/telemetry"
    empty = client.get(path).json()
    assert empty["total"] == 0 and empty["snapshot"] == 0 and empty["latest"] == []
    assert client.get(path + "/series").status_code == 404
    assert csv_rows(client.get(path + ".csv")) == []
    for index in range(620):
        add_sample(index % 2 + 1, index)
    first = client.get(path, params={"size": 100}).json()
    assert first["total"] == 620 and first["page"] == 1 and first["size"] == 100
    assert {r["board_id"] for r in first["latest"]} == {1, 2}
    snap = first["snapshot"]
    add_sample(1, 700)  # Kiriman baru setelah snapshot.
    pages = [client.get(path, params={"page": n, "size": 100, "snapshot": snap}).json()
             for n in range(1, 8)]
    ids = [r["id"] for page in pages for r in page["items"]]
    assert len(ids) == len(set(ids)) == 620
    assert all(p["total"] == 620 for p in pages)
    assert client.get(path).json()["total"] == 621
    params = {"board_id": 1, "snapshot": snap, "start": "2026-12-18T07:00:00+07:00",
              "end": "2026-12-18T00:02:00Z"}
    page = client.get(path, params=params).json()
    exported = client.get(path + ".csv", params=params)
    rows = csv_rows(exported)
    assert page["total"] == len(rows) == 3
    assert list(rows[0]) == ["board_id", "label", "architecture", "message_id", "observed_at", "received_at",
                             "soil_pct", "temp_c", "humidity_pct", "light_lux", "pump_status"]
    assert rows[0]["soil_pct"] == "0.0" and rows[0]["temp_c"] == "" and rows[0]["pump_status"] == "0"
    assert 'filename="telemetry_1_2026-12-18_2026-12-18.csv"' in exported.headers["content-disposition"]
    assert client.get(path, params={"start": "2026-12-19T00:00:00Z", "end": "2026-12-18T00:00:00Z"}).status_code == 422


def test_benchmark_exports_match_views(tmp_path, monkeypatch):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 2)
    monkeypatch.setattr(settings, "database_path", tmp_path / "benchmark.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    with TestClient(app) as client:
        sign_in(client)
        ready = Event()
        ready.set()
        client.app.state.mqtt_client = SimpleNamespace(is_connected=lambda: True,
            user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready))
        monkeypatch.setattr(settings, "mqtt_enabled", True)
        devices = ["SMARTPOT-EDGE-01", "SMARTPOT-CLOUD-01"]
        run = client.post("/api/v1/sessions", json={"test_type": "replay", "network_type": "lan",
                                                    "devices": devices}).json()["run_id"]
        for device in devices:
            receive_event(SessionEvent(run_id=run, device_id=device, kind="replay", event="ready",
                expected=2, dataset_id="dataset", model_id="model", firmware_version="v1"), device)
        for device in devices:
            for ordinal in range(2):
                receive_event(SessionEvent(run_id=run, device_id=device, kind="replay", event="result",
                    ordinal=ordinal, sample_id=ordinal, dataset_id="dataset", model_id="model",
                    status="ok" if ordinal == 0 else "timeout", reason=None if ordinal == 0 else "timeout",
                    features=[0.0] * 9 if ordinal == 0 else None, estimation_pct=0 if ordinal == 0 else None,
                    inference_us=0 if device.endswith("EDGE") else None,
                    server_inference_us=5 if device.endswith("CLOUD") else None), device)
            if device == devices[0]:
                receive_event(SessionEvent(run_id=run, device_id=device, kind="replay", event="done"), device)
        client.post(f"/api/v1/sessions/{run}/stop")
        manifest = client.get(f"/api/v1/sessions/{run}/export/manifest").json()
        assert manifest["status"] == "stopped" and manifest["devices"][devices[0]]["counts"]["received"] == 2
        with closing(connect_db()) as db:
            db.row_factory = sqlite3.Row
            replay = [dict(r) for r in db.execute("SELECT * FROM replay_data WHERE run_id=? ORDER BY record_id, architecture", (run,))]
            perf = [dict(r) for r in db.execute("SELECT * FROM benchmark_performance WHERE run_id=? ORDER BY record_id, architecture", (run,))]
        for name, expected, columns in (("replay_data", replay, 18), ("benchmark_performance", perf, 14)):
            response = client.get(f"/api/v1/sessions/{run}/export/{name}")
            assert f'filename="{run}_{name}_v1.csv"' in response.headers["content-disposition"]
            rows = csv_rows(response)
            assert len(rows) == 4 and len(rows[0]) == columns
            assert rows == [{k: "" if v is None else str(v) for k, v in row.items()} for row in expected]


def test_sessions_work_without_firmware_build_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "no_build.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    device = "SMARTPOT-CLOUD-01"
    with TestClient(app) as client:
        sign_in(client)
        ready = Event()
        ready.set()
        client.app.state.mqtt_client = SimpleNamespace(is_connected=lambda: True,
            user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready))
        monkeypatch.setattr(settings, "mqtt_enabled", True)
        # Payload lama firmware_builds kini ditolak karena extra="forbid".
        rejected = client.post("/api/v1/sessions", json={
            "test_type": "quick_snapshot", "network_type": "lan", "devices": [device],
            "firmware_builds": {device: {"profile": "remote-cloud", "build_report": "build.csv",
                                         "flash_used_bytes": 123, "static_ram_bytes": 45}},
        })
        assert rejected.status_code == 422

        run = client.post("/api/v1/sessions", json={"test_type": "quick_snapshot", "network_type": "lan",
                          "devices": [device], "attempts": 1}).json()["run_id"]
        base = dict(run_id=run, device_id=device, kind="quick_snapshot", model_id="model")
        receive_event(SessionEvent(**base, event="ready", expected=1, firmware_version="v1"), device)
        receive_event(SessionEvent(**base, event="result", ordinal=0, status="ok", features=[0] * 9,
                                   estimation_pct=0), device)
        rows = csv_rows(client.get(f"/api/v1/sessions/{run}/export/benchmark_performance"))
        assert len(rows[0]) == 14 and rows[0]["timing_scope"] == "feature_to_estimate"
        manifest = client.get(f"/api/v1/sessions/{run}/export/manifest").json()
        assert manifest["targets"]["cloud"]["firmware_version"] == "v1"
        for forbidden in ("build_verified", "flash_used_bytes", "static_ram_bytes", "build_report"):
            assert forbidden not in manifest["targets"]["cloud"]
        assert "firmware_builds" not in manifest["config"]
        snap_res = client.get(f"/api/v1/sessions/{run}/export/quick_snapshot_data")
        assert snap_res.status_code == 200
        assert f'filename="{run}_quick_snapshot_data_v1.csv"' in snap_res.headers["content-disposition"]
        snap_rows = csv_rows(snap_res)
        assert len(snap_rows[0]) == 20 and snap_rows[0]["record_id"] == "1"
        assert client.get(f"/api/v1/sessions/{run}/export/replay_data").status_code == 422
        assert client.get(f"/api/v1/sessions/{run}/export/unknown_format").status_code == 404
        assert client.get("/api/v1/sessions/missing-id/export/manifest").status_code == 404
