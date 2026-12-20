from time import perf_counter_ns

from core.model import ModelService

from features.predictions.schemas import PredictRequest, PredictResponse


def process_prediction(
    request: PredictRequest,
    model: ModelService,
) -> PredictResponse:
    start_ns = perf_counter_ns()

    estimation = model.predict(request.features)

    elapsed_ns = perf_counter_ns() - start_ns
    inference_us = elapsed_ns / 1000

    return PredictResponse(
        device_id=request.device_id,
        estimation_pct=estimation,
        inference_us=inference_us,
    )