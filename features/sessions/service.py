"""Layanan sesi pada tabel runs dan results."""
import csv
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from io import StringIO
from uuid import uuid4

from core.board_registry import load_registry
from core.database import connect_db
from features.sessions.contract import (
    PREPARE_TIMEOUT_S,
    active_phase_allows,
    command_config,
    expected_for,
    expected_timing_scope,
    is_paired_replay,
    progress_counts,
    session_expiry,
    validate_result,
)
from features.sessions.schemas import SessionCreate, SessionEvent

PREFIX = "smart_pot/sessions"
EVENT_TOPIC = PREFIX + "/+/event"
TERMINAL = {"completed", "failed", "stopped"}
FEATURES = ("lag1", "lag2", "lag3", "pump_lag1", "temp_c", "humidity_pct",
            "light_lux", "hour_sin", "hour_cos")
METRICS = ("feature_us", "inference_us", "server_inference_us", "response_us",
           "tx_payload_bytes", "rx_payload_bytes")
EXTRA_RESULT_FIELDS = ("input_timestamp", "soil_moisture_pct", "timing_scope",
                       "lag_imputed", "pump_lag_imputed")
RESULT_FIELDS = ("board_id", "attempt_no", "sample_id", "architecture", *FEATURES,
                 "estimation_pct", *EXTRA_RESULT_FIELDS, *METRICS, "status", "failure_reason")
BASE_CSV_COLUMNS = ("source", "run_id", "record_id", "architecture", "timestamp", "status", "failure_reason")
DATA_CSV_COLUMNS = (*BASE_CSV_COLUMNS, "estimation_pct", "soil_moisture_pct", *FEATURES)
SNAPSHOT_CSV_COLUMNS = (*DATA_CSV_COLUMNS, "lag_imputed", "pump_lag_imputed")
PERF_CSV_COLUMNS = (*BASE_CSV_COLUMNS, "timing_scope", "feature_us", "inference_us",
                    "server_inference_us", "response_us", "tx_payload_bytes", "rx_payload_bytes")


def mqtt_ready(client) -> bool:
    return bool(client and client.is_connected() and client.user_data_get().subscriptions_ready.is_set())


def command_topic(device_id: str) -> str:
    return f"{PREFIX}/{device_id}/command"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_manifest(db, run, status, manifest):
    db.execute("UPDATE runs SET status=?, manifest_json=? WHERE run_id=?",
               (status, json.dumps(manifest, allow_nan=False), run))


def fail_interrupted_sessions() -> None:
    """Satu proses layanan menguasai sesi perangkat selama masa hidupnya."""
    with closing(connect_db(existing=True)) as db, db:
        db.execute("""UPDATE runs SET status='failed',
                   manifest_json=json_set(manifest_json, '$.reason', 'server_restart',
                       '$.deadline', ?, '$.terminal_until', ?)
                   WHERE status IN ('preparing', 'running')""", (time.time(), time.time() + 60))


def create_session(request: SessionCreate) -> str:
    registry = load_registry()
    run = uuid4().hex[:24]
    devices, targets = {}, {}
    for device_id in request.devices:
        device = registry.resolve(device_id)
        if device.architecture in targets:
            raise ValueError("Pilih satu papan per arsitektur")
        devices[device_id] = {"ready": False, "done": False}
        targets[device.architecture] = {"board_id": device.board_id, "device_id": device_id,
                                        "model_id": None, "firmware_version": None}
    manifest = {"config": request.model_dump(exclude={"devices", "test_type", "network_type"}),
                "devices": devices, "targets": targets, "deadline": time.time() + PREPARE_TIMEOUT_S,
                "reason": None}
    if request.test_type == "replay":
        manifest["config"].pop("attempts", None)
    with closing(connect_db(existing=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for (raw,) in db.execute("SELECT manifest_json FROM runs WHERE status IN ('preparing','running')"):
            active = {t["board_id"] for t in json.loads(raw)["targets"].values()}
            if active.intersection(t["board_id"] for t in targets.values()):
                raise ValueError("Papan masih dipakai sesi aktif")
        db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, 'preparing', ?)",
                   (run, request.test_type, request.network_type, now_iso(), json.dumps(manifest)))
    return run


def get_session(run: str) -> dict | None:
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM runs WHERE run_id=?", (run,)).fetchone()
        if not row:
            return None
        manifest = json.loads(row["manifest_json"])
        results = []
        by_board = {t["board_id"]: d for d, t in (
            (t["device_id"], t) for t in manifest["targets"].values())}
        for item in db.execute("SELECT * FROM results WHERE run_id=? ORDER BY board_id, attempt_no", (run,)):
            r = dict(item)
            device = by_board[r["board_id"]]
            results.append({"run_id": run, "device_id": device, "architecture": r["architecture"],
                            "ordinal": r["attempt_no"] - 1, "attempt_no": r["attempt_no"],
                            "sample_id": r["sample_id"], "features": [r[k] for k in FEATURES]
                            if any(r[k] is not None for k in FEATURES) else None,
                            "estimation_pct": r["estimation_pct"],
                            "input_timestamp": r["input_timestamp"],
                            "soil_moisture_pct": r["soil_moisture_pct"],
                            "timing_scope": r["timing_scope"],
                            "lag_imputed": None if r["lag_imputed"] is None else bool(r["lag_imputed"]),
                            "pump_lag_imputed": None if r["pump_lag_imputed"] is None else bool(r["pump_lag_imputed"]),
                            "status": r["status"],
                            "reason": r["failure_reason"], "failure_reason": r["failure_reason"],
                            **{k: r[k] for k in METRICS}})
        devices = manifest["devices"]
        for device, state in devices.items():
            rows = [r for r in results if r["device_id"] == device]
            planned = state.get("expected")
            if row["test_type"] == "quick_snapshot":
                planned = manifest["config"]["attempts"]
            state["counts"] = progress_counts(rows, planned)
        return {"run_id": run, "test_type": row["test_type"], "network_type": row["network_type"],
                "created_at": row["created_at"], "status": row["status"], "reason": manifest.get("reason"),
                "phase": manifest.get("phase"),
                **({"dataset_id": manifest.get("dataset_id")} if row["test_type"] == "replay" else {}),
                "config": manifest["config"], "targets": manifest["targets"],
                "devices": devices, "results": results}


def list_sessions() -> list[dict]:
    with closing(connect_db(existing=True)) as db:
        return [dict(zip(("run_id", "test_type", "network_type", "created_at", "status"), row))
                for row in db.execute("SELECT run_id,test_type,network_type,created_at,status FROM runs ORDER BY created_at DESC")]


def stop_session(run: str) -> bool:
    with closing(connect_db(existing=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status,manifest_json FROM runs WHERE run_id=?", (run,)).fetchone()
        if not row or row[0] in TERMINAL:
            return False
        manifest = json.loads(row[1])
        manifest.update(reason="user_stop", deadline=time.time(), terminal_until=time.time() + 60)
        save_manifest(db, run, "stopped", manifest)
        return True


def _bool_to_int(value: bool | None) -> int | None:
    return None if value is None else int(bool(value))


def result_values(event: SessionEvent, device) -> tuple:
    features = event.features or [None] * 9
    metrics = {k: getattr(event, k) for k in METRICS}
    if event.kind == "quick_snapshot" and device.architecture == "cloud":
        if metrics["server_inference_us"] is None:
            metrics["server_inference_us"] = metrics["inference_us"]
        metrics["inference_us"] = None
    if event.status != "ok" and not event.reason:
        raise ValueError("Hasil gagal memerlukan alasan")
    timing_scope = event.timing_scope or expected_timing_scope(event.kind, device.architecture)
    lag_imputed = _bool_to_int(event.lag_imputed) if event.kind == "quick_snapshot" else None
    pump_lag_imputed = _bool_to_int(event.pump_lag_imputed) if event.kind == "quick_snapshot" else None
    return (device.board_id, event.ordinal + 1, event.sample_id if event.kind == "replay" else None,
            device.architecture, *features, event.estimation_pct if event.status == "ok" else None,
            event.input_timestamp, event.soil_moisture_pct, timing_scope, lag_imputed, pump_lag_imputed,
            *(metrics[k] for k in METRICS), event.status, None if event.status == "ok" else event.reason)


def _edge_replay_complete(db, run_id: str, edge_board_id: int, expected: int) -> bool:
    rows = db.execute(
        "SELECT DISTINCT sample_id FROM results WHERE run_id=? AND board_id=? AND sample_id IS NOT NULL",
        (run_id, edge_board_id),
    ).fetchall()
    indices = {r[0] for r in rows}
    return len(indices) == expected and indices == set(range(expected))


def receive_event(
    event: SessionEvent, topic_device: str, *, server_model_id: str | None = None,
) -> bool:
    if event.device_id != topic_device:
        raise ValueError("Identitas topik tidak cocok")
    device = load_registry().resolve(event.device_id)
    with closing(connect_db(existing=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT test_type,status,manifest_json FROM runs WHERE run_id=?", (event.run_id,)).fetchone()
        if not row or row[0] != event.kind:
            raise ValueError("Sesi tidak dikenal")
        kind, status, raw = row
        manifest = json.loads(raw)
        if event.device_id not in manifest["devices"]:
            raise ValueError("Perangkat bukan peserta sesi")
        state = manifest["devices"][event.device_id]
        target = manifest["targets"][device.architecture]
        if event.event == "result":
            if kind == "quick_snapshot" and event.sample_id is not None:
                raise ValueError("Quick Snapshot tidak memiliki sample_id")
            if event.firmware_version and event.firmware_version != state.get("firmware_version"):
                raise ValueError("Versi firmware tidak cocok")
            if state.get("expected") is None:
                raise ValueError("Hasil di luar sesi aktif")
            validate_result(
                event,
                expected=state["expected"],
                dataset_id=state.get("dataset_id"),
                model_id=state.get("model_id"),
                architecture=device.architecture,
            )
            values = result_values(event, device)
            columns = ",".join(RESULT_FIELDS)
            existing_result = db.execute(f"SELECT {columns} FROM results WHERE run_id=? AND board_id=? AND attempt_no=?",
                             (event.run_id, device.board_id, event.ordinal + 1)).fetchone()
            if existing_result:
                if tuple(existing_result) != values:
                    raise ValueError("Hasil bertentangan untuk percobaan yang sama")
                return True
        if status in TERMINAL or time.time() > manifest["deadline"]:
            raise ValueError("Sesi sudah berakhir")
        if event.event == "ready":
            if status != "preparing":
                return False
            if state["ready"]:
                if (event.model_id, event.firmware_version, event.dataset_id, event.expected) != (
                    state.get("model_id"), state.get("firmware_version"), state.get("dataset_id"), state.get("expected")
                ):
                    raise ValueError("Metadata ready bertentangan")
                return False
            expected = expected_for(kind, manifest["config"].get("attempts"))
            if kind == "quick_snapshot" and event.expected != expected:
                raise ValueError("Jumlah percobaan tidak sesuai")
            failure = None
            if not event.model_id or not event.firmware_version:
                failure = "missing_model_or_firmware"
            elif device.architecture == "cloud" and server_model_id and event.model_id != server_model_id:
                failure = "server_model_mismatch"
            elif kind == "replay" and not event.dataset_id:
                failure = "missing_dataset_id"
            elif kind == "replay" and event.expected != expected:
                failure = "replay_count_mismatch"
            state.update(ready=True, expected=expected, model_id=event.model_id,
                         firmware_version=event.firmware_version, dataset_id=event.dataset_id)
            target.update(model_id=event.model_id, firmware_version=event.firmware_version)
            if failure:
                status, manifest["reason"] = "failed", failure
            elif all(s["ready"] for s in manifest["devices"].values()):
                states = list(manifest["devices"].values())
                if kind == "replay" and any(len({s[k] for s in states}) != 1
                                            for k in ("expected", "dataset_id", "model_id")):
                    status, manifest["reason"] = "failed", "replay_metadata_mismatch"
                else:
                    if kind == "replay":
                        manifest["dataset_id"] = event.dataset_id
                    if is_paired_replay(kind, len(manifest["devices"])):
                        manifest["phase"] = "edge"
                    status = "running"
                    manifest["deadline"] = time.time() + manifest["config"]["timeout_s"]
        elif event.event == "result":
            if status != "running" or not state["ready"]:
                raise ValueError("Hasil di luar sesi aktif")
            if not active_phase_allows(manifest, device.architecture):
                raise ValueError("Hasil di luar fase aktif")
            placeholders = ",".join("?" for _ in values)
            db.execute(f"INSERT INTO results (run_id,{columns}) VALUES (?,{placeholders})", (event.run_id, *values))
        elif event.event == "done":
            if status != "running":
                return False
            if not active_phase_allows(manifest, device.architecture):
                return False
            state["done"] = True
            if manifest.get("phase") == "edge" and device.architecture == "edge":
                if _edge_replay_complete(db, event.run_id, device.board_id, state["expected"]):
                    manifest["phase"] = "cloud"
                    manifest["deadline"] = time.time() + manifest["config"]["timeout_s"]
                else:
                    # Done dini / indeks Edge belum lengkap: jangan mulai Cloud.
                    state["done"] = False
                    status = "failed"
                    manifest["reason"] = "edge_incomplete"
        elif event.event in {"error", "stopped"}:
            status, manifest["reason"] = "failed", event.reason or f"device_{event.event}"
        if status == "running" and all(s["done"] for s in manifest["devices"].values()):
            counts = dict(db.execute("SELECT board_id,count(*) FROM results WHERE run_id=? GROUP BY board_id", (event.run_id,)))
            if all(counts.get(t["board_id"], 0) == manifest["devices"][t["device_id"]]["expected"]
                   for t in manifest["targets"].values()):
                status = "completed"
        if status in TERMINAL:
            manifest["terminal_until"] = time.time() + 60
        save_manifest(db, event.run_id, status, manifest)
    return event.event == "result"


def dispatch_commands(client) -> None:
    now = time.time()
    commands = []
    with closing(connect_db(existing=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for run, kind, status, raw in db.execute("SELECT run_id,test_type,status,manifest_json FROM runs").fetchall():
            manifest = json.loads(raw)
            if status not in TERMINAL and manifest["deadline"] < now:
                status = "failed"
                manifest.update(reason="timeout", terminal_until=now + 60)
                save_manifest(db, run, status, manifest)
            if status in TERMINAL and manifest.get("terminal_until", 0) < now:
                continue
            action = {"preparing": "prepare", "running": "start", "completed": "release",
                      "failed": "stop", "stopped": "stop"}[status]
            config = command_config(kind, manifest["config"])
            for device, state in manifest["devices"].items():
                if status == "preparing" and state["ready"]:
                    continue
                if status == "running" and manifest.get("phase") == "edge" and device != manifest["targets"]["edge"]["device_id"]:
                    continue
                if status == "running" and manifest.get("phase") == "cloud" and device != manifest["targets"]["cloud"]["device_id"]:
                    continue
                expiry = now + 30 if status in TERMINAL else manifest["deadline"]
                board_expiry = session_expiry(action, expiry, config["timeout_s"],
                                              is_paired_replay(kind, len(manifest["devices"])),
                                              manifest.get("phase") == "edge")
                commands.append((command_topic(device), {"run_id": run, "kind": kind, "action": action,
                                 "expires_at": expiry, "session_expires_at": board_expiry,
                                 "config": config}))
    if mqtt_ready(client):
        for topic, payload in commands:
            client.publish(topic, json.dumps(payload), qos=1, retain=False)


def _csv_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return int(value)
    return value


def export_session_csv(run_id: str, *, performance: bool) -> str:
    session = get_session(run_id)
    if session is None:
        raise KeyError(run_id)
    source = session["test_type"]
    if performance:
        columns = PERF_CSV_COLUMNS
    elif source == "replay":
        columns = DATA_CSV_COLUMNS
    else:
        columns = SNAPSHOT_CSV_COLUMNS

    out = StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    order = (
        (lambda r: (r["attempt_no"], r["architecture"]))
        if performance
        else (lambda r: (r["sample_id"] if source == "replay" else r["attempt_no"], r["architecture"]))
    )
    for result in sorted(session["results"], key=order):
        architecture = result["architecture"]
        record_id = result["sample_id"] if source == "replay" else result["attempt_no"]
        status = result.get("status")
        failure_reason = (result.get("failure_reason") or result.get("reason")) if status != "ok" else None
        row = {
            "source": source,
            "run_id": run_id,
            "record_id": record_id,
            "architecture": architecture,
            "timestamp": result.get("input_timestamp"),
            "status": status,
            "failure_reason": failure_reason,
        }
        if performance:
            timing_scope = result.get("timing_scope") or expected_timing_scope(source, architecture)
            row.update({
                "timing_scope": timing_scope,
                "feature_us": result.get("feature_us"),
                "inference_us": result.get("inference_us"),
                "server_inference_us": result.get("server_inference_us"),
                "response_us": result.get("response_us"),
                "tx_payload_bytes": result.get("tx_payload_bytes"),
                "rx_payload_bytes": result.get("rx_payload_bytes"),
            })
        else:
            row["estimation_pct"] = result.get("estimation_pct") if status == "ok" else None
            row["soil_moisture_pct"] = result.get("soil_moisture_pct")
            features = result.get("features")
            if features is not None:
                row.update(zip(FEATURES, features))
            if source == "quick_snapshot":
                row["lag_imputed"] = result.get("lag_imputed")
                row["pump_lag_imputed"] = result.get("pump_lag_imputed")
        writer.writerow({k: _csv_value(v) for k, v in row.items()})
    return out.getvalue()
