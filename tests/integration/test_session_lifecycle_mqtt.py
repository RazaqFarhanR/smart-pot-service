import csv
import json
import os
import time
from contextlib import closing
from io import StringIO
from threading import Event
from queue import Queue, Empty
from types import SimpleNamespace

import pytest
import paho.mqtt.client as mqtt
from fastapi.testclient import TestClient
from auth_helpers import sign_in

from core.config import settings
from core.database import connect_db
from main import app
from features.sessions.schemas import SessionEvent
from features.sessions.service import dispatch_commands, fail_interrupted_sessions, receive_event
from .test_mqtt_telemetry_integration import broker, backend, wait_for

EDGE = "SMARTPOT-EDGE-01"
CLOUD = "SMARTPOT-CLOUD-01"


@pytest.fixture
def session_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "sessions.sqlite3")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    with TestClient(app) as client:
        sign_in(client)
        yield client


def enable_mqtt(client, monkeypatch, ready=True):
    subscribed = Event()
    if ready:
        subscribed.set()
    broker = SimpleNamespace(is_connected=lambda: True,
                             user_data_get=lambda: SimpleNamespace(subscriptions_ready=subscribed))
    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setitem(client.app.state._state, "mqtt_client", broker)


def start(client, devices, kind="replay", **extra):
    response = client.post("/api/v1/sessions", json={
        "test_type": kind, "network_type": "lan", "devices": devices, **extra})
    assert response.status_code == 201, response.text
    return response.json()["run_id"]


def event(run, device, kind, name, **fields):
    return SessionEvent(run_id=run, device_id=device, kind=kind, event=name, **fields)


def test_readiness_and_replay_lifecycle(session_client, monkeypatch):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 2)
    client = session_client
    body = {"test_type": "replay", "network_type": "lan", "devices": [EDGE, CLOUD]}
    assert client.post("/api/v1/sessions", json=body).status_code == 503
    enable_mqtt(client, monkeypatch, ready=False)
    assert client.post("/api/v1/sessions", json=body).status_code == 503
    enable_mqtt(client, monkeypatch)
    run = start(client, [EDGE, CLOUD])
    assert client.post("/api/v1/sessions", json=body).status_code == 409
    published = []
    ready = Event()
    ready.set()
    broker = SimpleNamespace(is_connected=lambda: True,
                             user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready),
                             publish=lambda topic, payload, **kw: published.append((topic, json.loads(payload), kw)))
    dispatch_commands(broker)
    assert len(published) == 2
    assert all(p[1]["action"] == "prepare" and p[2]["retain"] is False for p in published)
    assert all(p[1]["expires_at"] > time.time() for p in published)
    for device in (EDGE, CLOUD):
        receive_event(event(run, device, "replay", "ready", expected=2, dataset_id="dataset",
                            model_id="model", firmware_version="v1"), device, server_model_id="model")
    assert client.get(f"/api/v1/sessions/{run}").json()["status"] == "running"
    published.clear()
    dispatch_commands(broker)
    assert len(published) == 1 and published[0][0].endswith(f"/{EDGE}/command")
    assert published[0][1]["action"] == "start"
    # Cloud belum boleh mengirim hasil baru selama fase Edge
    with pytest.raises(ValueError, match="fase"):
        receive_event(event(run, CLOUD, "replay", "result", ordinal=0, sample_id=0, dataset_id="dataset",
                            model_id="model", status="ok", features=[0.0] * 9, estimation_pct=0), CLOUD)
    for device in (EDGE, CLOUD):
        result = event(run, device, "replay", "result", ordinal=0, sample_id=0, dataset_id="dataset",
                       model_id="model", status="ok", features=[0.0] * 9, estimation_pct=0,
                       feature_us=0, inference_us=5 if device == EDGE else None,
                       server_inference_us=7 if device == CLOUD else None, response_us=9)
        assert receive_event(result, device, server_model_id="model")
        assert receive_event(result, device, server_model_id="model")
        with pytest.raises(ValueError, match="bertentangan"):
            receive_event(result.model_copy(update={"estimation_pct": 1}), device)
        failed = event(run, device, "replay", "result", ordinal=1, sample_id=1, dataset_id="dataset",
                       model_id="model", status="timeout", reason="cloud_timeout")
        receive_event(failed, device)
        receive_event(event(run, device, "replay", "done"), device)
        if device == EDGE:
            assert client.get(f"/api/v1/sessions/{run}").json()["phase"] == "cloud"
            published.clear()
            dispatch_commands(broker)
            assert len(published) == 1 and published[0][0].endswith(f"/{CLOUD}/command")
            assert published[0][1]["action"] == "start"
    detail = client.get(f"/api/v1/sessions/{run}").json()
    assert detail["status"] == "completed"
    assert detail["devices"][EDGE]["counts"] == {"planned": 2, "received": 2, "ok": 1, "failed": 1, "missing": 0}
    assert [r["attempt_no"] for r in detail["results"]] == [1, 2, 1, 2]
    assert receive_event(result, device)  # ACK ulang tetap sah setelah selesai.
    rows = list(csv.DictReader(StringIO(client.get(f"/api/v1/sessions/{run}/export/replay_data").text)))
    assert len(rows) == 4 and len(rows[0]) == 18
    assert rows[0]["estimation_pct"] == "0.0" and rows[2]["failure_reason"] == "cloud_timeout"
    assert client.get("/api/v1/sessions").json()[0]["run_id"] == run
    published.clear()
    dispatch_commands(broker)
    assert all(p[1]["action"] == "release" for p in published)


def test_quick_partial_stop_restart_and_metadata(session_client, monkeypatch):
    client = session_client
    enable_mqtt(client, monkeypatch)
    device = "SMARTPOT-CLOUD-01"
    run = start(client, [device], "quick_snapshot", attempts=3)
    receive_event(event(run, device, "quick_snapshot", "ready", expected=3, model_id="model",
                        firmware_version="v1"), device, server_model_id="model")
    receive_event(event(run, device, "quick_snapshot", "result", ordinal=0, model_id="model",
                        status="ok", features=[1.0] * 9, estimation_pct=42, inference_us=21), device)
    assert client.post(f"/api/v1/sessions/{run}/stop").json()["stopped"]
    detail = client.get(f"/api/v1/sessions/{run}").json()
    assert detail["reason"] == "user_stop" and detail["devices"][device]["counts"]["missing"] == 2
    assert detail["results"][0]["inference_us"] is None
    assert detail["results"][0]["server_inference_us"] == 21
    assert detail["results"][0]["sample_id"] is None
    assert client.get(f"/api/v1/sessions/{run}/export/replay_data").status_code == 422
    perf = list(csv.DictReader(StringIO(client.get(f"/api/v1/sessions/{run}/export/benchmark_performance").text)))
    assert len(perf[0]) == 14 and perf[0]["timing_scope"] == "feature_to_estimate"
    assert detail["targets"]["cloud"]["firmware_version"] == "v1"
    assert "flash_used_bytes" not in detail["targets"]["cloud"]
    assert "build_verified" not in detail["targets"]["cloud"]
    second = start(client, [device], "quick_snapshot", attempts=1)
    fail_interrupted_sessions()
    assert client.get(f"/api/v1/sessions/{second}").json()["reason"] == "server_restart"


def test_paired_replay_early_edge_done_never_starts_cloud(session_client, monkeypatch):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 2)
    client = session_client
    enable_mqtt(client, monkeypatch)
    run = start(client, [EDGE, CLOUD])
    for device in (EDGE, CLOUD):
        receive_event(event(run, device, "replay", "ready", expected=2, dataset_id="dataset",
                            model_id="model", firmware_version="v1"), device, server_model_id="model")
    # Hanya kirim 1 dari 2 hasil Edge lalu kirim done dini.
    receive_event(event(run, EDGE, "replay", "result", ordinal=0, sample_id=0, dataset_id="dataset",
                        model_id="model", status="ok", features=[0.0] * 9, estimation_pct=40.0), EDGE)
    receive_event(event(run, EDGE, "replay", "done"), EDGE)
    detail = client.get(f"/api/v1/sessions/{run}").json()
    assert detail["status"] == "failed"
    assert detail["reason"] == "edge_incomplete"
    assert detail["phase"] == "edge"
    published = []
    ready = Event()
    ready.set()
    broker = SimpleNamespace(is_connected=lambda: True,
                             user_data_get=lambda: SimpleNamespace(subscriptions_ready=ready),
                             publish=lambda topic, payload, **kw: published.append((topic, json.loads(payload))))
    dispatch_commands(broker)
    assert all(p[1]["action"] == "stop" for p in published)


def test_reject_mismatched_metadata_and_timeout(session_client, monkeypatch):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 2)
    enable_mqtt(session_client, monkeypatch)
    run = start(session_client, [EDGE, CLOUD])
    receive_event(event(run, EDGE, "replay", "ready", expected=2, dataset_id="a",
                        model_id="model", firmware_version="v1"), EDGE)
    receive_event(event(run, CLOUD, "replay", "ready", expected=2, dataset_id="b",
                        model_id="model", firmware_version="v1"), CLOUD, server_model_id="model")
    assert session_client.get(f"/api/v1/sessions/{run}").json()["reason"] == "replay_metadata_mismatch"
    run = start(session_client, [CLOUD])
    receive_event(event(run, CLOUD, "replay", "ready", expected=1, dataset_id="a",
                        model_id="bad", firmware_version="v1"), CLOUD, server_model_id="model")
    assert session_client.get(f"/api/v1/sessions/{run}").json()["reason"] == "server_model_mismatch"
    run = start(session_client, [EDGE])
    with closing(connect_db()) as db, db:
        db.execute("UPDATE runs SET manifest_json=json_set(manifest_json,'$.deadline',0) WHERE run_id=?", (run,))
    dispatch_commands(SimpleNamespace(is_connected=lambda: False))
    assert session_client.get(f"/api/v1/sessions/{run}").json()["reason"] == "timeout"


@pytest.mark.skipif(os.getenv("RUN_MQTT_INTEGRATION") != "1", reason="Broker uji belum diaktifkan")
def test_candidate_session_mqtt_roundtrip(backend, broker, monkeypatch):
    monkeypatch.setattr("features.sessions.contract.REPLAY_SAMPLES", 1)
    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setitem(app.state._state, "mqtt_client", backend)
    client = TestClient(app)
    from core.auth import AdminSessions
    monkeypatch.setitem(app.state._state, "admin", AdminSessions())
    sign_in(client)
    device = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="b6-device")
    messages, subscribed = Queue(), Event()
    device.on_subscribe = lambda *args: subscribed.set()
    device.on_message = lambda c, u, m: messages.put((m.topic, json.loads(m.payload)))
    prefix = f"smart_pot/sessions/{EDGE}"
    device.connect("127.0.0.1", broker.port)
    device.subscribe([(prefix + "/command", 1), (prefix + "/ack", 1)])
    device.loop_start()

    def wait_message(topic, action=None):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                name, body = messages.get(timeout=0.2)
            except Empty:
                continue
            if name == topic and (action is None or body.get("action") == action):
                return body
        pytest.fail(f"Pesan belum diterima: {topic}")

    try:
        assert subscribed.wait(10)
        run = start(client, [EDGE])
        dispatch_commands(backend)
        assert wait_message(prefix + "/command", "prepare")["run_id"] == run
        base = {"run_id": run, "device_id": EDGE, "kind": "replay", "model_id": "model"}
        def send(payload):
            device.publish(prefix + "/event", json.dumps({**base, **payload}), qos=1).wait_for_publish(5)
        send({"event": "ready", "expected": 1, "dataset_id": "dataset", "firmware_version": "v1"})
        wait_for(lambda: client.get(f"/api/v1/sessions/{run}").json()["status"] == "running", "sesi berjalan")
        dispatch_commands(backend)
        wait_message(prefix + "/command", "start")
        result = {"event": "result", "ordinal": 0, "sample_id": 0, "dataset_id": "dataset",
                  "status": "ok", "features": [1] * 9, "estimation_pct": 42}
        send(result)
        assert wait_message(prefix + "/ack")["ordinal"] == 0
        with closing(connect_db()) as db:
            assert db.execute("SELECT count(*) FROM results WHERE run_id=?", (run,)).fetchone()[0] == 1
        send(result)
        assert wait_message(prefix + "/ack")["ordinal"] == 0
        send({"event": "done"})
        wait_for(lambda: client.get(f"/api/v1/sessions/{run}").json()["status"] == "completed", "sesi selesai")
        dispatch_commands(backend)
        wait_message(prefix + "/command", "release")
    finally:
        device.disconnect()
        device.loop_stop()


@pytest.mark.skipif(os.getenv("RUN_MQTT_INTEGRATION") != "1", reason="Broker uji belum diaktifkan")
@pytest.mark.parametrize("broker", [True], indirect=True)
def test_broker_authentication_and_command_acl(broker):
    clients = []
    def connect(user, password):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client.username_pw_set(user, password)
        connected, result = Event(), []
        client.on_connect = lambda c, u, f, reason, p: (result.append(reason.is_failure), connected.set())
        client.connect("127.0.0.1", broker.port)
        client.loop_start()
        clients.append(client)
        assert connected.wait(10)
        return client, result[0]

    try:
        _, failed = connect("device", "wrong-password")
        assert failed
        device, failed = connect("device", "test-password")
        assert not failed
        backend, failed = connect("backend", "test-password")
        assert not failed
        subscribed, messages = Event(), Queue()
        topic = "smart_pot/sessions/test/command"
        device.on_subscribe = lambda *args: subscribed.set()
        device.on_message = lambda c, u, m: messages.put(m.payload)
        device.subscribe(topic, qos=1)
        assert subscribed.wait(10)
        device.publish(topic, "unauthorized", qos=1).wait_for_publish(timeout=5)
        backend.publish(topic, "authorized", qos=1).wait_for_publish(timeout=5)
        assert messages.get(timeout=10) == b"authorized"
        with pytest.raises(Empty):
            messages.get(timeout=0.5)
    finally:
        for client in clients:
            client.disconnect()
            client.loop_stop()
