from contextlib import closing

from core.board_registry import load_registry
from core.database import connect_db


def list_devices() -> list[dict]:
    registry = load_registry()
    with closing(connect_db(existing=True)) as db:
        rows = []
        for board in sorted(registry.boards, key=lambda b: b.board_id):
            _, devices = registry.board_devices(board.board_id)
            received = db.execute("SELECT MAX(received_at) FROM telemetry WHERE board_id=?",
                                  (board.board_id,)).fetchone()[0]
            rows.append({"board_id": board.board_id, "label": board.label,
                         "architecture": board.architecture, "device_id": devices[0].device_id,
                         "last_received_at": received})
    return rows


def insert_telemetry(
    row: dict[str, str | float | None],
    *,
    topic: str | None = None,
    payload_json: str | None = None,
    message_id: str | None = None,
    pump_status: int | None = None,
) -> int:
    if (topic is None) != (payload_json is None):
        raise ValueError("Topic dan payload_json harus diberikan bersama")

    if message_id is not None and topic is None:
        raise ValueError("message_id memerlukan pesan MQTT")

    device = load_registry().resolve(row["device_id"], architecture=row["architecture"], topic=topic)
    values = {**row, "board_id": device.board_id, "message_id": message_id,
              "pump_status": pump_status, "payload_json": payload_json}
    with closing(connect_db(existing=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if message_id is not None:
            old = db.execute("SELECT id, payload_json FROM telemetry WHERE board_id=? AND message_id=?",
                             (device.board_id, message_id)).fetchone()
            if old:
                if old[1] != payload_json:
                    raise ValueError("message_id bertentangan")
                return old[0]
        cursor = db.execute("""INSERT INTO telemetry
            (board_id, message_id, observed_at, received_at, soil_pct, temp_c, humidity_pct,
             light_lux, pump_status, payload_json)
            VALUES (:board_id, :message_id, :observed_at, :received_at, :soil_pct, :temp_c,
                    :humidity_pct, :light_lux, :pump_status, :payload_json)""", values)
        return cursor.lastrowid
