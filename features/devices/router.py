from datetime import timezone

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime

from features.devices import service as device_service
from features.telemetry.repository import list_devices

router = APIRouter(prefix="/api/v1", tags=["Devices"])


@router.get("/devices/{board_id}/diagnostics")
def read_diagnostics(board_id: int):
    return device_service.diagnostics(board_id)


@router.get("/devices/{board_id}/events")
def read_events(board_id: int, limit: int = Query(default=20, ge=1, le=100)):
    return device_service.events(board_id, limit)


@router.get("/devices")
def read_devices() -> list[dict]:
    return list_devices()


@router.get("/devices/{board_id}/latest")
def read_latest_telemetry(board_id: int):
    reading = device_service.latest(board_id)
    if reading is None:
        raise HTTPException(
            status_code=404,
            detail="Pembacaan perangkat belum tersedia",
        )
    return reading


@router.get("/devices/{board_id}/telemetry")
def read_telemetry_history(
    board_id: int,
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
    limit: int = Query(default=50, ge=1, le=500),
):
    if start is not None and end is not None and start > end:
        raise HTTPException(
            status_code=422,
            detail="start harus sebelum atau sama dengan end",
        )

    start_utc = (
        start.astimezone(timezone.utc).isoformat()
        if start is not None else None
    )
    end_utc = (
        end.astimezone(timezone.utc).isoformat()
        if end is not None else None
    )

    return device_service.history(board_id, start_utc, end_utc, limit)
