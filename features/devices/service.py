import json
import re
import sqlite3
from contextlib import closing

from core.database import connect_db
from features.telemetry.routine import attach_routine, latest_diagnostic, telemetry_events
from core.board_registry import Board, load_registry

READ_COLUMNS = ("id", "board_id", "message_id", "observed_at", "received_at", "soil_pct",
                "temp_c", "humidity_pct", "light_lux", "pump_status")


class BoardNotFound(LookupError):
    pass


def resolve_board(identifier: int) -> tuple[Board, str]:
    try:
        board, devices = load_registry().board_devices(identifier)
    except LookupError as exc:
        raise BoardNotFound(str(exc)) from exc
    return board, devices[0].device_id


def reading_dict(row: sqlite3.Row | None, board: Board, device_id: str) -> dict | None:
    if row is None:
        return None
    return {**{key: row[key] for key in READ_COLUMNS}, "device_id": device_id,
            "label": board.label, "architecture": board.architecture}


def _latest(db: sqlite3.Connection, board: Board, device_id: str, *, received: bool = False):
    order = "received_at" if received else "observed_at"
    row = db.execute(f"SELECT * FROM telemetry WHERE board_id=? ORDER BY {order} DESC, id DESC LIMIT 1",
                     (board.board_id,)).fetchone()
    return reading_dict(row, board, device_id), row


def _interval(payload: dict) -> int | None:
    decision = payload.get("decision")
    value = decision.get("interval_minutes") if isinstance(decision, dict) else None
    return value if type(value) is int and value > 0 else None


def latest(identifier: int) -> dict | None:
    board, device_id = resolve_board(identifier)
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        reading = _latest(db, board, device_id)[0]
        if reading:
            attach_routine(db, reading, board.board_id, device_id, None)
        return reading


def history(identifier: int, start: str | None, end: str | None, limit: int) -> list[dict]:
    board, device_id = resolve_board(identifier)
    query, args = "SELECT * FROM telemetry WHERE board_id=?", [board.board_id]
    for clause, value in ((" AND observed_at>=?", start), (" AND observed_at<=?", end)):
        if value is not None:
            query += clause
            args.append(value)
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        return [reading_dict(row, board, device_id) for row in db.execute(
            query + " ORDER BY observed_at DESC, id DESC LIMIT ?", [*args, limit])]


def _session_events(db: sqlite3.Connection, board_id: int, limit: int) -> list[dict]:
    items = []
    for row in db.execute("""SELECT r.*, s.created_at, s.manifest_json FROM results r
            JOIN runs s ON s.run_id=r.run_id WHERE r.board_id=?
            ORDER BY s.created_at DESC, r.attempt_no DESC, r.run_id DESC LIMIT ?""", (board_id, limit)):
        target = (json.loads(row["manifest_json"]).get("targets") or {}).get(row["architecture"]) or {}
        reason = row["failure_reason"]
        if reason and not re.fullmatch(r"[a-zA-Z0-9_ -]{1,100}", reason):
            reason = "reason_unavailable"
        items.append({"received_at": None, "event_at": row["created_at"], "time_source": "run_created_at",
                      "kind": "Hasil sesi", "status": row["status"], "reason": reason,
                      "run_id": row["run_id"], "model_id": target.get("model_id"),
                      "estimation_pct": row["estimation_pct"],
                      "inference_us": row["server_inference_us"] if row["architecture"] == "cloud"
                      else row["inference_us"], "response_us": row["response_us"]})
    return items


def diagnostics(identifier: int) -> dict:
    board, device_id = resolve_board(identifier)
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        reading, _ = _latest(db, board, device_id)
        received, _ = _latest(db, board, device_id, received=True)
        diagnostic_time, payload = latest_diagnostic(db, board.board_id, device_id)
        diagnostic = payload.get("diagnostics")
        diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
        return {"device_id": device_id, "board_id": board.board_id, "label": board.label,
                "architecture": board.architecture, "reading": reading,
                "last_inference": attach_routine(db, reading, board.board_id, device_id,
                    next(iter(_session_events(db, board.board_id, 1)), None)),
                "last_received_at": received["received_at"] if received else None,
                "wifi_rssi": diagnostic.get("wifi_rssi"), "free_heap_bytes": diagnostic.get("free_heap_bytes"),
                "sd_card_ok": diagnostic.get("sd_card_ok"),
                "interval_minutes": _interval(payload) if payload.get("decision") else None,
                "diagnostic_received_at": diagnostic_time,
                "firmware_version": payload.get("firmware_version")}


def events(identifier: int, limit: int) -> list[dict]:
    board, _ = resolve_board(identifier)
    with closing(connect_db(existing=True)) as db:
        db.row_factory = sqlite3.Row
        items = telemetry_events(db, board.board_id, limit)
        items.extend(_session_events(db, board.board_id, limit))
    items.sort(key=lambda item: item.get("received_at") or item.get("event_at") or "", reverse=True)
    return items[:limit]
