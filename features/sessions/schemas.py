from typing import Literal
from pydantic import BaseModel, Field, FiniteFloat, model_validator

SessionType = Literal["replay", "quick_snapshot"]


class SessionCreate(BaseModel):
    model_config = {"extra": "forbid"}
    test_type: SessionType
    devices: list[str] = Field(min_length=1, max_length=2)
    attempts: int = Field(default=10, ge=1, le=1000)
    gap_ms: int = Field(default=500, ge=100, le=60000)
    timeout_s: int = Field(default=1800, ge=30, le=86400)
    network_type: Literal["lan", "internet"]
    network_notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def targets(self):
        allowed = {"SMARTPOT-EDGE-01", "SMARTPOT-CLOUD-01"}
        if len(set(self.devices)) != len(self.devices) or not set(self.devices) <= allowed:
            raise ValueError("Perangkat tidak sesuai jenis sesi")
        return self

class SessionEvent(BaseModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,24}$")
    device_id: str
    event: Literal["ready", "result", "done", "error", "stopped"]
    kind: SessionType
    expected: int | None = Field(default=None, ge=1, le=1000000)
    dataset_id: str | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=100)
    firmware_version: str | None = Field(default=None, min_length=1, max_length=100)
    ordinal: int | None = Field(default=None, ge=0)
    sample_id: int | None = Field(default=None, ge=0)
    features: list[FiniteFloat] | None = Field(default=None, min_length=9, max_length=9)
    estimation_pct: FiniteFloat | None = None
    status: str | None = None
    reason: str | None = None
    input_timestamp: str | None = None
    soil_moisture_pct: FiniteFloat | None = Field(default=None, ge=0, le=100)
    timing_scope: Literal["feature_to_estimate", "inference_only", "publish_to_reply"] | None = None
    feature_us: int | None = Field(default=None, ge=0)
    inference_us: int | None = Field(default=None, ge=0)
    server_inference_us: int | None = Field(default=None, ge=0)
    response_us: int | None = Field(default=None, ge=0)
    tx_payload_bytes: int | None = Field(default=None, ge=0)
    rx_payload_bytes: int | None = Field(default=None, ge=0)
    history_lags_available: int | None = Field(default=None, ge=0, le=3)
    lag_imputed: bool | None = None
    pump_lag_imputed: bool | None = None

    @model_validator(mode="after")
    def result_fields(self):
        if self.event == "result":
            if self.ordinal is None or self.status not in {"ok", "timeout", "error", "stopped", "invalid_response", "model_mismatch"}:
                raise ValueError("Hasil memerlukan ordinal dan status")
            if self.status == "ok" and (self.features is None or self.estimation_pct is None):
                raise ValueError("Hasil berhasil memerlukan fitur dan estimasi")
            if self.kind == "replay" and self.sample_id is None:
                raise ValueError("Replay memerlukan sample_id")
        if self.event == "ready" and self.expected is None:
            raise ValueError("Ready memerlukan jumlah hasil")
        return self
