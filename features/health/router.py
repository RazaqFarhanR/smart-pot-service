import sqlite3
from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException, Request
from core.auth import require_admin
from core.database import SchemaError, connect_db, validate_schema

from core.config import settings

router = APIRouter(tags=["Health"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready", dependencies=[Depends(require_admin)])
def readiness(request: Request) -> dict[str, str]:
    try:
        with closing(connect_db(existing=True)) as connection:
            validate_schema(connection)

    except (sqlite3.Error, SchemaError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Database belum siap",
        ) from exc

    client = request.app.state.mqtt_client

    if settings.mqtt_enabled:
        if client is None or not client.is_connected():
            raise HTTPException(
                status_code=503,
                detail="MQTT belum terhubung",
            )

        state = client.user_data_get()

        if not state.subscriptions_ready.is_set():
            raise HTTPException(
                status_code=503,
                detail="Langganan MQTT belum dikonfirmasi",
            )

        mqtt_status = "subscribed"
    else:
        mqtt_status = "disabled"

    return {
        "status": "ready",
        "database": "ok",
        "mqtt": mqtt_status,
    }
