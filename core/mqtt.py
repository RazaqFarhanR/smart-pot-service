import json
import logging
import paho.mqtt.client as mqtt
from time import perf_counter_ns

from pydantic import ValidationError
from core.config import settings

from dataclasses import dataclass, field
from threading import Event

from features.telemetry.repository import insert_telemetry
from features.telemetry.schemas import TelemetryInput, Esp32Telemetry
from features.telemetry.service import normalize_telemetry, map_esp32_telemetry

from features.predictions.service import process_prediction
from features.predictions.schemas import MqttPredictRequest, MqttPredictResponse, MqttRequestIdentity
from core.model import ModelService
from features.sessions.service import EVENT_TOPIC, receive_event, PREFIX
from features.sessions.schemas import SessionEvent
from core.board_registry import load_registry

logger = logging.getLogger(__name__)


def prediction_trace(stage: str, identity, **details) -> None:
    logger.info("mqtt_prediction %s", json.dumps({
        "stage": stage, "device_id": identity.device_id, "run_id": identity.run_id,
        "cycle_id": identity.cycle_id, "request_id": identity.request_id, **details,
    }, ensure_ascii=True))

@dataclass
class MqttState:
    model: ModelService
    subscriptions_ready: Event = field(default_factory=Event)
    pending_subscriptions: set[int] = field(default_factory=set)
    subscription_topics: dict[int, str] = field(default_factory=dict)

def on_connect(client, userdata, flags, reason_code, properties):
    userdata.subscriptions_ready.clear()
    userdata.pending_subscriptions.clear()
    userdata.subscription_topics.clear()

    if reason_code.is_failure:
        logger.error("Koneksi MQTT gagal: %s", reason_code)
        return

    topics = (
        settings.mqtt_topic,
        settings.mqtt_infer_request_topic,
        EVENT_TOPIC,
    )

    for topic in topics:
        result, mid = client.subscribe(topic, qos=1)

        if result != mqtt.MQTT_ERR_SUCCESS:
            logger.error("Gagal meminta langganan: %s", topic)
            return

        userdata.pending_subscriptions.add(mid)
        userdata.subscription_topics[mid] = topic

    logger.info("Terhubung ke broker MQTT")

def on_message(client, userdata, message):
    try:
        if message.topic.startswith(PREFIX + "/") and message.topic.endswith("/event"):
            if getattr(message, "retain", False):
                logger.warning("Kejadian sesi retained ditolak")
                return
            parts = message.topic.split("/")
            if len(parts) != 4:
                raise ValueError("Topik sesi tidak valid")
            event = SessionEvent.model_validate_json(message.payload)
            ack = receive_event(event, parts[2], server_model_id=userdata.model.model_id)
            if ack:
                client.publish(f"{PREFIX}/{event.device_id}/ack",
                               json.dumps({"run_id": event.run_id, "ordinal": event.ordinal}),
                               qos=1, retain=False)
            return
        if message.topic == settings.mqtt_infer_request_topic:
            handle_prediction(client, userdata.model, message, userdata)
            return

        registry = load_registry()
        device = next((d for d in registry.devices if d.telemetry_topic == message.topic), None)

        if device is None:
            logger.warning("Topik telemetri tidak dikenal: %s", message.topic)
            return

        device_id, architecture = device.device_id, device.architecture

        payload = Esp32Telemetry.model_validate_json(message.payload)

        if payload.device_id != device_id:
            logger.warning("Identitas perangkat tidak sesuai topik")
            return
        registry.resolve(payload.device_id, architecture=architecture, topic=message.topic)

        reading = map_esp32_telemetry(
            payload,
            architecture=architecture,
            device_timezone=settings.device_timezone,
        )

        row = normalize_telemetry(reading)

        row_id = insert_telemetry(
            row,
            topic=message.topic,
            payload_json=message.payload.decode("utf-8"),
            message_id=payload.message_id,
            pump_status=payload.pump.status,
        )

        logger.info("Telemetri tersimpan dengan ID %s", row_id)

    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Pesan MQTT tidak valid (%s)", type(exc).__name__)

    except Exception:
        logger.exception("Gagal menyimpan telemetri MQTT")

def on_subscribe(client, userdata, mid, reason_codes, properties):
    if mid not in userdata.pending_subscriptions:
        return
    if any(code.is_failure for code in reason_codes):
        userdata.subscriptions_ready.clear()
        logger.error("Langganan MQTT ditolak: %s", mid)
        return

    logger.info("mqtt_suback topic=%s mid=%s", userdata.subscription_topics.pop(mid, None), mid)

    userdata.pending_subscriptions.discard(mid)

    if not userdata.pending_subscriptions:
        userdata.subscriptions_ready.set()


def on_disconnect(client, userdata, flags, reason_code, properties):
    userdata.subscriptions_ready.clear()
    userdata.pending_subscriptions.clear()
    userdata.subscription_topics.clear()

def start_mqtt(model) -> mqtt.Client:
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=settings.mqtt_client_id,
    )

    client.user_data_set(MqttState(model=model))
    if settings.mqtt_username:
        client.username_pw_set(settings.mqtt_username, settings.mqtt_password)
    if settings.mqtt_tls:
        client.tls_set(ca_certs=str(settings.mqtt_ca_file) if settings.mqtt_ca_file else None)
    client.on_connect = on_connect
    client.on_message = on_message
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect

    client.connect_async(
        settings.mqtt_host,
        settings.mqtt_port,
        keepalive=60,
    )
    client.loop_start()

    return client


def stop_mqtt(client: mqtt.Client) -> None:
    client.disconnect()
    client.loop_stop()


def handle_prediction(
    client: mqtt.Client,
    model: ModelService,
    message: mqtt.MQTTMessage,
    state: MqttState | None = None,
) -> None:
    try:
        request = MqttPredictRequest.model_validate_json(message.payload)
    except ValidationError as exc:
        logger.warning("Permintaan prediksi MQTT tidak valid")
        try:
            identity = MqttRequestIdentity.model_validate_json(message.payload)
        except ValidationError:
            return
        response = MqttPredictResponse(
            **identity.model_dump(), status="error", server_us=0,
            model_id=model.model_id, reason="invalid_request",
        )
        prediction_trace("invalid_request", identity)
        publish_prediction(client, response, state)
        return

    prediction_trace("request_validated", request)
    started_ns = perf_counter_ns()
    try:
        prediction = process_prediction(request, model)
        response = MqttPredictResponse(
            device_id=request.device_id,
            run_id=request.run_id,
            cycle_id=request.cycle_id,
            request_id=request.request_id,
            status="ok",
            estimation_pct=prediction.estimation_pct,
            server_us=int(prediction.inference_us),
            model_id=model.model_id,
        )
    except Exception:
        logger.exception("Inferensi MQTT gagal untuk %s", request.request_id)
        response = MqttPredictResponse(
            device_id=request.device_id,
            run_id=request.run_id,
            cycle_id=request.cycle_id,
            request_id=request.request_id,
            status="error",
            server_us=(perf_counter_ns() - started_ns) // 1_000,
            model_id=model.model_id,
            reason="model_error",
        )

    prediction_trace("inference_finished", response, status=response.status,
                     server_us=response.server_us, model_id=response.model_id)

    publish_prediction(client, response, state)


def publish_prediction(client, response: MqttPredictResponse, state: MqttState | None) -> None:
    publication = client.publish(
        settings.mqtt_infer_response_topic,
        response.model_dump_json(),
        qos=0,
    )
    if publication.rc != mqtt.MQTT_ERR_SUCCESS:
        prediction_trace("publish_failed", response, rc=publication.rc)
        logger.warning(
            "Balasan MQTT gagal dijadwalkan untuk %s (rc=%s)",
            response.request_id,
            publication.rc,
        )
    else:
        prediction_trace("publish_queued", response, mid=getattr(publication, "mid", None))
