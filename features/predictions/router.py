from fastapi import APIRouter, Request

from features.predictions.schemas import PredictRequest, PredictResponse
from features.predictions.service import process_prediction

router = APIRouter(prefix="/api/v1", tags=["Predictions"])


@router.post("/predict", response_model=PredictResponse)
def predict(
    payload: PredictRequest,
    request: Request,
) -> PredictResponse:
    model = request.app.state.model

    return process_prediction(payload, model)