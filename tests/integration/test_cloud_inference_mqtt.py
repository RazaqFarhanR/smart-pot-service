import json
import os
from queue import Queue
from threading import Event

import paho.mqtt.client as mqtt
import pytest

from core.config import settings
from core.model import ModelService
from features.predictions.schemas import PredictRequest
from features.predictions.service import process_prediction
from .test_mqtt_telemetry_integration import broker, backend, wait_for

def test_server_inference_timer_uses_model_duration(monkeypatch):
    import features.predictions.service as prediction
    from types import SimpleNamespace

    clock = iter((1_000, 4_500))
    monkeypatch.setattr(prediction, "perf_counter_ns", lambda: next(clock))
    result = process_prediction(PredictRequest(device_id="test", features=[1.0] * 9),
                                SimpleNamespace(predict=lambda _: 0.0))
    assert result.estimation_pct == 0
    assert result.inference_us == 3.5


@pytest.mark.skipif(os.getenv("RUN_MQTT_INTEGRATION") != "1", reason="Uji broker terisolasi belum diaktifkan")
def test_cloud_request_response_and_puback(backend, broker, monkeypatch):
    import core.mqtt as service

    model = ModelService(settings.resolved_model_path)
    backend.user_data_get().model = model
    traces = []
    monkeypatch.setattr(service, "prediction_trace",
                        lambda stage, identity, **details: traces.append((stage, identity, details)))
    device = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="b5-cloud-simulator")
    subscribed, messages = Event(), Queue()
    device.on_subscribe = lambda *args: subscribed.set()
    device.on_message = lambda client, userdata, message: messages.put(json.loads(message.payload))
    device.connect("127.0.0.1", broker.port)
    device.subscribe(settings.mqtt_infer_response_topic, qos=1)
    device.loop_start()
    request = {"device_id": "SMARTPOT-CLOUD-01", "run_id": "routine_test",
               "cycle_id": 1, "request_id": "req1",
               "features": [44, 45, 46, 0, 25, 78, 0, 0, 1]}
    try:
        assert subscribed.wait(10)
        assert backend.user_data_get().subscriptions_ready.is_set()
        device.publish(settings.mqtt_infer_request_topic, json.dumps(request), qos=1).wait_for_publish(5)
        response = messages.get(timeout=10)
        assert all(response[key] == request[key] for key in ("device_id", "run_id", "cycle_id", "request_id"))
        assert response["status"] == "ok"
        assert response["model_id"] == model.model_id
        assert response["estimation_pct"] == pytest.approx(model.predict(request["features"]))
        assert response["server_us"] >= 0
        wait_for(lambda: any(t[0] == "publish_queued" for t in traces), "Antrean publish respons")
        assert {"request_validated", "inference_finished", "publish_queued"} <= {
            t[0] for t in traces
        }

        invalid = {**request, "cycle_id": 2, "request_id": "req2", "features": [1] * 8}
        device.publish(settings.mqtt_infer_request_topic, json.dumps(invalid), qos=1).wait_for_publish(5)
        response = messages.get(timeout=10)
        assert response["request_id"] == "req2"
        assert response["status"] == "error" and response["reason"] == "invalid_request"
        assert response["estimation_pct"] is None
    finally:
        device.disconnect()
        device.loop_stop()
