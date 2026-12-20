from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, FiniteFloat


class TelemetryInput(BaseModel):
    device_id: str = Field(min_length=1)
    architecture: Literal["edge", "cloud"]
    observed_at: AwareDatetime
    soil_pct: float | None = Field(default=None, ge=0, le=100)
    temp_c: float | None = None
    humidity_pct: float | None = Field(default=None, ge=0, le=100)
    light_lux: float | None = Field(default=None, ge=0)


class Esp32SensorData(BaseModel):
    soil_moisture_pct: float | None = Field(default=None, ge=0, le=100)
    soil_moisture_raw: int | None = None
    temp_c: float | None = None
    humidity_pct: float | None = Field(default=None, ge=0, le=100)
    light_lux: float | None = Field(default=None, ge=0)


class Esp32PumpData(BaseModel):
    status: int = Field(ge=0, le=1)


class Esp32History(BaseModel):
    lag1: float | None = None
    lag2: float | None = None
    lag3: float | None = None


class Esp32Decision(BaseModel):
    threshold_pct: float = Field(ge=0, le=100)
    interval_minutes: int = Field(gt=0)


class Esp32Diagnostics(BaseModel):
    wifi_rssi: int
    sd_card_ok: bool
    free_heap_bytes: int = Field(ge=0)


class RoutineInference(BaseModel):
    model_config = {"strict": True}
    status: Literal["ok", "diagnostic", "skipped", "error", "timeout"]
    model_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    estimation_pct: FiniteFloat | None = None
    inference_us: int | None = Field(default=None, ge=0)
    response_us: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")


class Esp32Telemetry(BaseModel):
    message_id: str | None = Field(default=None, min_length=1, max_length=100)
    device_id: str = Field(min_length=1)
    timestamp: str
    data: Esp32SensorData
    pump: Esp32PumpData
    history: Esp32History
    decision: Esp32Decision
    diagnostics: Esp32Diagnostics