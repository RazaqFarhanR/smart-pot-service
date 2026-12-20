from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from features.telemetry.schemas import Esp32Telemetry, TelemetryInput

def normalize_telemetry(
    reading: TelemetryInput,
) -> dict[str, str | float | None]:
    return {
        "device_id": reading.device_id,
        "architecture": reading.architecture,
        "observed_at": reading.observed_at.astimezone(
            timezone.utc
        ).isoformat(),
        "received_at": datetime.now(timezone.utc).isoformat(),
        "soil_pct": reading.soil_pct,
        "temp_c": reading.temp_c,
        "humidity_pct": reading.humidity_pct,
        "light_lux": reading.light_lux,
    }

def map_esp32_telemetry(
    payload: Esp32Telemetry,
    architecture: str,
    device_timezone: str,
) -> TelemetryInput:
    observed_at = datetime.fromisoformat(payload.timestamp)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=ZoneInfo(device_timezone))

    return TelemetryInput(
        device_id=payload.device_id,
        architecture=architecture,
        observed_at=observed_at,
        soil_pct=payload.data.soil_moisture_pct,
        temp_c=payload.data.temp_c,
        humidity_pct=payload.data.humidity_pct,
        light_lux=payload.data.light_lux,
    )
