import main as app_module

from fastapi.testclient import TestClient
from core.config import settings

import pytest
from pydantic import ValidationError

from features.predictions.schemas import PredictRequest
from features.predictions.service import process_prediction


class FakeModel:
    def predict(self, values: list[float]) -> float:
        return 42.5


def test_process_prediction() -> None:
    request = PredictRequest(
        device_id="cloud-test-01",
        features=[1.0] * 9,
    )

    response = process_prediction(request, FakeModel())

    assert response.device_id == "cloud-test-01"
    assert response.estimation_pct == 42.5
    assert response.inference_us >= 0


def test_rejects_incorrect_feature_count() -> None:
    with pytest.raises(ValidationError):
        PredictRequest(
            device_id="cloud-test-01",
            features=[1.0] * 8,
        )

def test_predict_endpoint_returns_estimation(prediction_client) -> None:
    response = prediction_client.post(
        "/api/v1/predict",
        json={
            "device_id": "cloud-test-01",
            "features": [1.0] * 9,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["device_id"] == "cloud-test-01"
    assert data["estimation_pct"] == 42.5
    assert data["inference_us"] >= 0

def test_predict_endpoint_rejects_invalid_features(
    prediction_client,
) -> None:
    response = prediction_client.post(
        "/api/v1/predict",
        json={
            "device_id": "cloud-test-01",
            "features": [1.0] * 8,
        },
    )

    assert response.status_code == 422

@pytest.fixture
def prediction_client(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_path", tmp_path / "test.sqlite3"
    )
    monkeypatch.setattr(settings, "mqtt_enabled", False)

    monkeypatch.setattr(
        app_module,
        "ModelService",
        lambda model_path: FakeModel(),
    )

    from fastapi import FastAPI
    from features.predictions.router import router
    development_app = FastAPI(lifespan=app_module.lifespan)
    development_app.include_router(router)
    with TestClient(development_app) as client:
        yield client