import json
import os
import time
from queue import Empty, Queue

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.publish import single

from core.config import settings
from core.mqtt import start_mqtt, stop_mqtt
from features.sessions.service import dispatch_commands


@pytest.mark.skipif(not os.getenv("TEST_MQTT_PORT"), reason="Broker uji belum disediakan")
def test_broker_telemetry(client, monkeypatch):
    port = int(os.environ["TEST_MQTT_PORT"])
    monkeypatch.setattr(settings, "mqtt_host", "127.0.0.1")
    monkeypatch.setattr(settings, "mqtt_port", port)
    monkeypatch.setattr(settings, "mqtt_tls", False)
    monkeypatch.setattr(settings, "mqtt_username", None)
    monkeypatch.setattr(settings, "mqtt_topic", "smart_pot/+/telemetry")
    monkeypatch.setattr(settings, "mqtt_client_id", "smart-pot-integration-test")
    connection = start_mqtt(client.app.state.model)
    try:
        deadline = time.monotonic() + 10
        while not connection.user_data_get().subscriptions_ready.is_set():
            if time.monotonic() > deadline:
                pytest.fail("Broker tidak mengonfirmasi langganan")
            time.sleep(0.05)
        payload = {
            "device_id": "SMARTPOT-CLOUD-01",
            "message_id": "integration-test:1",
            "timestamp": "2026-12-18 09:19:33",
            "data": {"soil_moisture_pct": 14.27},
            "pump": {"status": 0}, "history": {},
            "decision": {"threshold_pct": 50, "interval_minutes": 30},
            "diagnostics": {"wifi_rssi": -46, "sd_card_ok": False, "free_heap_bytes": 1000},
        }
        single("smart_pot/cloud/telemetry", json.dumps(payload),
               qos=1, hostname="127.0.0.1", port=port)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            response = client.get("/api/v1/devices/2/latest")
            if response.status_code == 200:
                assert response.json()["soil_pct"] == 14.27
                break
            time.sleep(0.05)
        else:
            pytest.fail("Telemetri belum tersimpan")
    finally:
        stop_mqtt(connection)


@pytest.mark.skipif(not os.getenv("TEST_MQTT_PORT"), reason="Broker uji belum disediakan")
def test_broker_session_roundtrip(client, monkeypatch):
    port = int(os.environ["TEST_MQTT_PORT"])
    monkeypatch.setattr(settings, "mqtt_host", "127.0.0.1")
    monkeypatch.setattr(settings, "mqtt_port", port)
    monkeypatch.setattr(settings, "mqtt_tls", False)
    monkeypatch.setattr(settings, "mqtt_username", None)
    monkeypatch.setattr(settings, "mqtt_password", None)
    monkeypatch.setattr(settings, "mqtt_client_id", "smart-pot-session-test")
    backend = start_mqtt(client.app.state.model)
    monkeypatch.setattr(settings, "mqtt_enabled", True)
    monkeypatch.setitem(client.app.state._state, "mqtt_client", backend)
    device = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="session-test-device")
    messages = Queue()
    device.on_message = lambda c, u, m: messages.put((m.topic, json.loads(m.payload)))
    device_id = "SMARTPOT-CLOUD-01"
    prefix = f"smart_pot/sessions/{device_id}"

    def wait_until(predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        pytest.fail("Pertukaran sesi MQTT tidak selesai")

    def wait_message(topic, action=None):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                received_topic, payload = messages.get(timeout=0.2)
            except Empty:
                continue
            if received_topic == topic and (action is None or payload.get("action") == action):
                return payload
        pytest.fail(f"Pesan {topic} belum diterima")

    try:
        wait_until(backend.user_data_get().subscriptions_ready.is_set)
        device.connect("127.0.0.1", port)
        device.subscribe([(prefix + "/command", 1), (prefix + "/ack", 1)])
        device.loop_start()
        run = client.post("/api/v1/sessions", json={
            "test_type": "quick_snapshot", "network_type": "lan", "devices": [device_id], "attempts": 1,
        }).json()["run_id"]
        dispatch_commands(backend)
        assert wait_message(prefix + "/command", "prepare")["run_id"] == run
        base = {"run_id": run, "device_id": device_id, "kind": "quick_snapshot",
                "model_id": client.app.state.model.model_id}
        ready = {**base, "event": "ready", "expected": 1, "firmware_version": "0.1.0"}
        device.publish(prefix + "/event", json.dumps(ready), qos=1)
        wait_until(lambda: client.get(f"/api/v1/sessions/{run}").json()["status"] == "running")
        dispatch_commands(backend)
        wait_message(prefix + "/command", "start")
        result = {**base, "event": "result", "ordinal": 0, "status": "ok",
                  "features": [1.0] * 9, "estimation_pct": 42.5}
        device.publish(prefix + "/event", json.dumps(result), qos=1)
        assert wait_message(prefix + "/ack")["ordinal"] == 0
        device.publish(prefix + "/event", json.dumps({**base, "event": "done"}), qos=1)
        wait_until(lambda: client.get(f"/api/v1/sessions/{run}").json()["status"] == "completed")
    finally:
        device.disconnect()
        device.loop_stop()
        stop_mqtt(backend)
