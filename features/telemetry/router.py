from datetime import timezone
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime
from features.telemetry.queries import export_telemetry_csv, get_telemetry_page

router = APIRouter(prefix="/api/v1/telemetry", tags=["Data Logger"])


def parse_date_range(start: AwareDatetime | None, end: AwareDatetime | None) -> tuple[str | None, str | None]:
    if start and end and start > end:
        raise HTTPException(422, "Waktu akhir harus setelah waktu mulai")
    return (start.astimezone(timezone.utc).isoformat() if start else None,
            end.astimezone(timezone.utc).isoformat() if end else None)


@router.get("")
def page(board_id: int | None = None, start: AwareDatetime | None = None,
         end: AwareDatetime | None = None, page: int = Query(1, ge=1),
         size: int = Query(50, ge=1, le=500), snapshot: int | None = Query(None, ge=0)):
    first, last = parse_date_range(start, end)
    return get_telemetry_page(board_id, first, last, page, size, snapshot)


@router.get(".csv")
def export(board_id: int | None = None, start: AwareDatetime | None = None,
           end: AwareDatetime | None = None, snapshot: int | None = Query(None, ge=0)):
    first, last = parse_date_range(start, end)
    name = f"telemetry_{board_id if board_id is not None else 'all'}_{first[:10] if first else 'awal'}_{last[:10] if last else 'akhir'}.csv"
    return StreamingResponse(export_telemetry_csv(board_id, first, last, snapshot), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
