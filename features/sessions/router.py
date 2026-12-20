from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from features.sessions.schemas import SessionCreate
from features.sessions.service import create_session, export_session_csv, get_session, list_sessions, mqtt_ready, stop_session
from core.config import settings

router = APIRouter(prefix="/api/v1/sessions", tags=["Sessions"])


@router.post("", status_code=201)
def create(request: SessionCreate, http_request: Request):
    client = getattr(http_request.app.state, "mqtt_client", None)
    if not settings.mqtt_enabled or not mqtt_ready(client):
        raise HTTPException(503, "MQTT belum siap")
    try:
        return {"run_id": create_session(request)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
def list_all():
    return list_sessions()


@router.get("/{run_id}")
def detail(run_id: str):
    session = get_session(run_id)
    if session is None:
        raise HTTPException(404, "Sesi tidak ditemukan")
    return session


@router.post("/{run_id}/stop")
def stop(run_id: str):
    if get_session(run_id) is None:
        raise HTTPException(404, "Sesi tidak ditemukan")
    return {"stopped": stop_session(run_id)}


@router.get("/{run_id}/export/{export_format}")
def export(run_id: str, export_format: str):
    if export_format not in {"manifest", "replay_data", "quick_snapshot_data", "benchmark_performance"}:
        raise HTTPException(404, "Format tidak dikenal")
    session = get_session(run_id)
    if session is None:
        raise HTTPException(404, "Sesi tidak ditemukan")
    if export_format == "manifest":
        import json
        return Response(json.dumps({key: value for key, value in session.items() if key != "results"}),
                        media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{run_id}_manifest.json"'})
    if export_format == "replay_data" and session["test_type"] != "replay":
        raise HTTPException(422, "CSV Data replay hanya tersedia untuk Replay")
    if export_format == "quick_snapshot_data" and session["test_type"] != "quick_snapshot":
        raise HTTPException(422, "CSV Data snapshot hanya tersedia untuk Quick Snapshot")
    content = export_session_csv(run_id, performance=export_format == "benchmark_performance")
    return Response(
        content, media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{run_id}_{export_format}_v1.csv"'},
    )
