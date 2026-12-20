"""Pisahkan estimasi pengamatan dari hasil terakhir yang diterima."""
import json
import sqlite3

from features.telemetry.schemas import RoutineInference


def latest_diagnostic(db: sqlite3.Connection, board_id: int, device_id: str) -> tuple[str | None, dict]:
    query = """SELECT t.received_at, t.payload_json FROM telemetry t WHERE t.board_id=?
        AND CASE WHEN json_valid(t.payload_json) THEN json_type(t.payload_json, '$.diagnostics') END = 'object'
        ORDER BY t.received_at DESC, t.id DESC"""
    for received, payload in db.execute(query, (board_id,)):
        value = json.loads(payload)
        if any(k in value["diagnostics"] for k in ("wifi_rssi", "free_heap_bytes", "sd_card_ok")):
            return received, value
    return None, {}


def routine_event(raw: str | None, architecture: str, received_at: str) -> dict | None:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or "inference" not in payload:
            return None
        result = RoutineInference.model_validate(payload["inference"])
    except ValueError:
        return None
    if result.status in ("ok", "diagnostic") and result.estimation_pct is None:
        return None
    kind = ("Diagnostik " if result.status == "diagnostic" else "Rutin ") + architecture.title()
    return {**result.model_dump(), "kind": kind,
            "estimation_pct": result.estimation_pct if result.status in ("ok", "diagnostic") else None,
            "received_at": received_at, "run_id": None}


def attach_routine(db: sqlite3.Connection, reading: dict | None, board_id: int,
                   device_id: str, previous: dict | None) -> dict | None:
    if not reading:
        return previous
    query = "SELECT t.received_at, t.payload_json FROM telemetry t WHERE t.board_id=?"
    current = db.execute(query + " AND t.id=?", (board_id, reading["id"])).fetchone()
    event = routine_event(current[1], reading["architecture"], current[0]) if current else None
    reading["estimation_pct"] = event["estimation_pct"] if event and event["status"] == "ok" else None
    for received, payload in db.execute(query + """
            AND CASE WHEN json_valid(t.payload_json) THEN json_extract(t.payload_json, '$.inference.status') END
                IN ('ok', 'diagnostic', 'error', 'timeout')
            ORDER BY t.received_at DESC, t.id DESC""", (board_id,)):
        event = routine_event(payload, reading["architecture"], received)
        if event:
            if previous and (previous.get("received_at") or previous.get("event_at") or "") > received:
                return previous
            return event
    return previous


def telemetry_events(db: sqlite3.Connection, board_id: int, limit: int) -> list[dict]:
    query = """SELECT t.received_at, b.architecture, t.payload_json
               FROM telemetry t JOIN boards b USING(board_id) WHERE t.board_id=?"""
    events = []
    for received, arch, raw in db.execute(query + " ORDER BY t.received_at DESC, t.id DESC LIMIT ?", (board_id, limit)):
        result = routine_event(raw, arch, received)
        if result:
            events.append(result)
        events.append({"received_at": received, "kind": "Telemetri", "status": "ok",
                       "reason": None, "run_id": None, "model_id": None, "estimation_pct": None,
                       "inference_us": None, "response_us": None})
    return events
