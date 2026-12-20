import csv
import sqlite3
from contextlib import closing
from io import StringIO

from core.board_registry import load_registry
from core.database import connect_db

FIELDS = ("board_id", "label", "architecture", "message_id", "observed_at", "received_at",
          "soil_pct", "temp_c", "humidity_pct", "light_lux", "pump_status")


def telemetry_query(db: sqlite3.Connection) -> str:
    names = {d.board_id: d.device_id for d in load_registry().devices if d.telemetry_topic}
    db.create_function("firmware_id", 1, names.get, deterministic=True)
    return """SELECT t.id, b.board_id, b.label, firmware_id(b.board_id) AS device_id,
        b.architecture, t.message_id, t.observed_at, t.received_at, t.soil_pct,
        t.temp_c, t.humidity_pct, t.light_lux, t.pump_status
        FROM telemetry t JOIN boards b ON b.board_id=t.board_id"""


def filters(board_id: int | None, start: str | None, end: str | None,
            snapshot: int | None = None) -> tuple[str, list]:
    clauses, values = [], []
    for condition, value in (("b.board_id=?", board_id), ("t.observed_at>=?", start),
                             ("t.observed_at<=?", end), ("t.id<=?", snapshot)):
        if value is not None:
            clauses.append(condition)
            values.append(value)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


def get_telemetry_page(board_id: int | None, start: str | None, end: str | None,
                       page: int, size: int, snapshot: int | None) -> dict:
    with closing(connect_db()) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if snapshot is None:
            snapshot = db.execute("SELECT COALESCE(MAX(id),0) FROM telemetry").fetchone()[0]
        where, args = filters(board_id, start, end, snapshot)
        query = telemetry_query(db) + where
        total = db.execute(f"SELECT COUNT(*) FROM ({query})", args).fetchone()[0]
        rows = db.execute(query + " ORDER BY t.observed_at DESC, t.id DESC LIMIT ? OFFSET ?",
                          [*args, size, (page - 1) * size]).fetchall()
        latest = db.execute(f"""SELECT board_id, label, MAX(device_id) AS device_id, MAX(received_at) AS received_at
            FROM ({query}) GROUP BY board_id, label ORDER BY board_id""", args).fetchall()
        return {"items": [dict(r) for r in rows], "page": page, "size": size, "total": total, "snapshot": snapshot,
                "latest": [dict(r) for r in latest]}


def export_telemetry_csv(board_id: int | None, start: str | None, end: str | None, snapshot: int | None):
    where, args = filters(board_id, start, end, snapshot)
    with closing(connect_db()) as db:
        db.row_factory = sqlite3.Row
        cursor = db.execute(telemetry_query(db) + where + " ORDER BY t.observed_at ASC, t.id ASC", args)
        buffer = StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        yield buffer.getvalue()
        for row in cursor:
            buffer.seek(0)
            buffer.truncate(0)
            writer.writerow(dict(row))
            yield buffer.getvalue()
