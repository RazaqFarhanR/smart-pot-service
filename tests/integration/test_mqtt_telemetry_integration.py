"""Jalankan dengan RUN_MQTT_INTEGRATION=1 dan paket amqtt."""
import json
import os
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from threading import Event
from queue import Queue
from types import SimpleNamespace

import paho.mqtt.client as mqtt
import pytest

from core.config import settings
from core.database import connect_db, init_db
from core.mqtt import start_mqtt, stop_mqtt


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MQTT_INTEGRATION") != "1", reason="Uji broker terisolasi belum diaktifkan"
)


def wait_for(predicate, description, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail(f"Timeout menunggu {description}")


@pytest.fixture
def broker(tmp_path, request):
    # Port dialokasikan oleh OS. Broker hanya mendengarkan loopback.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = None
    secure = getattr(request, "param", False)
    log = (tmp_path / "broker.log").open("w", encoding="utf-8")

    def listening():
        if process.poll() is not None:
            pytest.fail("Proses broker berhenti; periksa broker.log")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            return False

    def start():
        nonlocal process
        args = [sys.executable, str(Path(__file__).with_name("mqtt_test_broker.py")), str(port)]
        if secure:
            args.append(str(tmp_path))
        process = subprocess.Popen(
            args,
            stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONPATH": os.getenv("MQTT_TEST_BROKER_PYTHONPATH", "")},
        )
        wait_for(listening, "broker")

    def stop():
        nonlocal process
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process = None

    try:
        start()
        yield SimpleNamespace(port=port, start=start, stop=stop, secure=secure)
    finally:
        stop()
        log.close()


@pytest.fixture
def backend(tmp_path, monkeypatch, broker):
    for key, value in {
        "database_path": tmp_path / "b4.sqlite3",
        "mqtt_host": "127.0.0.1", "mqtt_port": broker.port, "mqtt_tls": False,
        "mqtt_username": "backend" if broker.secure else None,
        "mqtt_password": "test-password" if broker.secure else None, "mqtt_client_id": "b4-isolated-backend",
        "mqtt_topic": "smart_pot/+/telemetry", "device_timezone": "Asia/Jakarta",
    }.items():
        monkeypatch.setattr(settings, key, value)
    init_db()
    model = SimpleNamespace(model_id="test_model", predict=lambda _: 42.0)
    connection = start_mqtt(model)
    wait_for(connection.user_data_get().subscriptions_ready.is_set, "SUBACK backend")
    yield connection
    stop_mqtt(connection)


def rows():
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM telemetry ORDER BY id")]


def payload(device, message_id):
    return {
        "device_id": f"SMARTPOT-{device.upper()}-01", "message_id": message_id,
        "timestamp": "2026-12-18 09:19:33",
        "data": {"soil_moisture_pct": 0, "temp_c": None,
                 "humidity_pct": 0, "light_lux": 0},
        "pump": {"status": 0}, "history": {},
        "decision": {"threshold_pct": 50, "interval_minutes": 30},
        "diagnostics": {"wifi_rssi": -46, "sd_card_ok": False, "free_heap_bytes": 1000},
        "inference": {"status": "error", "model_id": "test_model", "reason": "model_error"},
    }


def test_mqtt_telemetry_and_reconnect(broker, backend):
    publisher = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="b4-isolated-publisher")

    def connect():
        publisher.connect("127.0.0.1", broker.port)
        publisher.loop_start()

    def disconnect():
        publisher.disconnect()
        publisher.loop_stop()

    def publish(device, data, qos=1):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        info = publisher.publish(f"smart_pot/{device}/telemetry", raw, qos=qos)
        info.wait_for_publish(timeout=5)
        assert info.is_published()

    connect()
    try:
        edge, cloud = payload("edge", "shared"), payload("cloud", "shared")
        cloud["timestamp"] = "2026-12-18T02:19:33Z"
        publish("edge", edge)
        publish("cloud", cloud)
        wait_for(lambda: len(rows()) == 2, "dua baris telemetri")
        saved = rows()
        assert {r["board_id"] for r in saved} == {1, 2}
        for row in saved:
            assert row["observed_at"] == "2026-12-18T02:19:33+00:00"
            assert datetime.fromisoformat(row["received_at"]).utcoffset() == timezone.utc.utcoffset(None)
            assert (row["soil_pct"], row["temp_c"], row["humidity_pct"],
                    row["light_lux"], row["pump_status"]) == (0, None, 0, 0, 0)
            assert json.loads(row["payload_json"])["inference"]["status"] == "error"

        publish("edge", edge)
        publish("edge", {**edge, "timestamp": "2026-12-18 09:20:00"})
        publish("edge", cloud)
        publish("edge", b"{broken")
        publish("edge", {**edge, "timestamp": "invalid", "message_id": "bad-time"})
        publish("edge", {**edge, "message_id": None})
        publish("edge", {**edge, "message_id": None})
        publish("edge", {**edge, "message_id": "barrier"})
        wait_for(lambda: len(rows()) >= 5, "pesan penanda")
        assert len(rows()) == 5
        assert sum(r["message_id"] is None for r in rows()) == 2

        # Backend berhenti. QoS 0 yang dikirim saat tidak berlangganan hilang.
        stop_mqtt(backend)
        publish("edge", {**edge, "message_id": "offline-1"}, qos=0)
        publish("edge", {**edge, "message_id": "offline-2"}, qos=0)
        disconnect()
        broker.stop()
        broker.start()
        restarted = start_mqtt(SimpleNamespace(model_id="test_model"))
        try:
            wait_for(restarted.user_data_get().subscriptions_ready.is_set, "SUBACK setelah restart")
            connect()
            publish("edge", {**edge, "message_id": "after-restart"}, qos=0)
            publish("edge", {**edge, "message_id": "final-barrier"})
            wait_for(lambda: any(r["message_id"] == "final-barrier" for r in rows()), "pesan setelah restart")
            ids = {r["message_id"] for r in rows()}
            assert "after-restart" in ids
            assert not ids.intersection({"offline-1", "offline-2"})
            print("QoS 0 saat backend offline: dikirim 2, tersimpan 0, hilang 2.")
            disconnect()
            broker.stop()
            wait_for(lambda: not restarted.user_data_get().subscriptions_ready.is_set(),
                     "backend mendeteksi broker putus")
            broker.start()
            wait_for(restarted.user_data_get().subscriptions_ready.is_set,
                     "SUBACK otomatis setelah broker pulih", timeout=30)
            connect()
            publish("cloud", {**cloud, "message_id": "auto-reconnect"}, qos=0)
            publish("cloud", {**cloud, "message_id": "reconnect-barrier"})
            wait_for(lambda: any(r["message_id"] == "reconnect-barrier" for r in rows()),
                     "telemetri setelah sambung otomatis")
            assert any(r["message_id"] == "auto-reconnect" for r in rows())
        finally:
            stop_mqtt(restarted)
    finally:
        disconnect()


def test_cloud_prediction_failure_does_not_block_telemetry(broker, backend):
    def fail(_):
        raise RuntimeError("model uji gagal")

    backend.user_data_get().model.predict = fail
    device = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="b4-cloud-test")
    subscribed, messages = Event(), Queue()
    device.on_subscribe = lambda *args: subscribed.set()
    device.on_message = lambda client, userdata, message: messages.put(json.loads(message.payload))
    device.connect("127.0.0.1", broker.port)
    device.subscribe(settings.mqtt_infer_response_topic, qos=1)
    device.loop_start()
    try:
        assert subscribed.wait(10)
        request = {"device_id": "SMARTPOT-CLOUD-01", "run_id": "test",
                   "cycle_id": 1, "request_id": "test:1", "features": [1.0] * 9}
        device.publish(settings.mqtt_infer_request_topic, json.dumps(request), qos=1).wait_for_publish(5)
        response = messages.get(timeout=10)
        assert response["status"] == "error"
        assert response["reason"] == "model_error"
        device.publish("smart_pot/cloud/telemetry",
                       json.dumps(payload("cloud", "failed-inference")), qos=1).wait_for_publish(5)
        wait_for(lambda: any(r["message_id"] == "failed-inference" for r in rows()),
                 "telemetri setelah inferensi gagal")
    finally:
        device.disconnect()
        device.loop_stop()
