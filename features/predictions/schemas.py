from pydantic import BaseModel, Field, FiniteFloat
from typing import Literal

class PredictRequest(BaseModel):
    device_id: str = Field(min_length=1)
    features: list[FiniteFloat] = Field(
        min_length=9,
        max_length=9,
    )


class PredictResponse(BaseModel):
    device_id: str
    estimation_pct: float
    inference_us: float = Field(ge=0)


class MqttPredictRequest(PredictRequest):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,24}$")
    cycle_id: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=31)
    input_timestamp: str | None = None
    sample_id: int | None = Field(default=None, ge=0)
    dataset_id: str | None = Field(default=None, min_length=1, max_length=100)
    model_id: str | None = Field(default=None, min_length=1, max_length=100)


class MqttRequestIdentity(BaseModel):
    device_id: str = Field(min_length=1)
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,24}$")
    cycle_id: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=31)


class MqttPredictResponse(BaseModel):
    device_id: str
    run_id: str
    cycle_id: int
    request_id: str
    status: Literal["ok", "error"]
    estimation_pct: FiniteFloat | None = None
    server_us: int = Field(ge=0)
    model_id: str
    reason: str | None = None
