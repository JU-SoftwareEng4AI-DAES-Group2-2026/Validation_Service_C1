"""Integration tests: C1 loads its model from a temporary SQLite MLflow registry,
or falls back to the bundled copy.

No MLflow server is needed: the registry is a SQLite file in a temp folder.
"""

import json
import logging
import time

import joblib
import mlflow
import numpy as np
import pytest
from fastapi.testclient import TestClient
from mlflow import MlflowClient
from sklearn.mixture import GaussianMixture

from validation_service_c1 import model_registry
from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.model_registry import BUNDLE_INFO, MODEL_ALIAS, MODEL_NAME
from validation_service_c1.receive_chunks import app
from validation_service_c1.unusual_condition import OUTPUT, UnusualConditionDetector

NORMAL_CENTRE = [50.0, 3.0, 100.0, 1500.0, 210.0]


@pytest.fixture
def registry(tmp_path, monkeypatch) -> MlflowClient:
    """An empty registry in tmp_path, used by both the test and C1."""
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    mlflow.set_experiment(
        experiment_id=mlflow.create_experiment(
            "test", artifact_location=(tmp_path / "artifacts").as_uri()
        )
    )
    return MlflowClient()


def register_model(tmp_path) -> str:
    """Log a small NORMAL-mode detector and register it; returns the version."""
    rng = np.random.default_rng(0)
    X = rng.normal(NORMAL_CENTRE, 1.0, size=(500, len(SENSOR_DATA)))
    gmm = GaussianMixture(random_state=42).fit(X)
    path = tmp_path / "model.joblib"
    groups = {
        ("NORMAL", "no_drift"): {
            "gmm": gmm,
            "threshold": np.quantile(gmm.score_samples(X), 0.001),
            "n": 500,
        }
    }
    joblib.dump({"groups": groups}, path)
    with mlflow.start_run():
        info = mlflow.pyfunc.log_model(
            name="model",
            python_model=UnusualConditionDetector(),
            artifacts={"model": str(path)},
            registered_model_name=MODEL_NAME,
        )
    version = str(info.registered_model_version)
    MlflowClient().set_model_version_tag(
        MODEL_NAME, version, "model_type", "GaussianMixture"
    )
    return version


def test_champion_is_loaded_at_startup(registry, tmp_path):
    version = register_model(tmp_path)
    registry.set_registered_model_alias(MODEL_NAME, MODEL_ALIAS, version)

    with TestClient(app) as client:
        assert client.get("/v1/model").json() == {
            "name": MODEL_NAME,
            "version": 1,
            "alias": MODEL_ALIAS,
            "model_type": "GaussianMixture",
            "source": "registry",
        }
        assert client.get("/health").json()["model_source"] == "registry"
        detector = app.state.model.detector
        row = {"operating_mode": "NORMAL", **dict(zip(SENSOR_DATA, NORMAL_CENTRE))}
        assert detector.detect(row)[OUTPUT] is False


def test_moving_champion_and_restarting_switches_model(registry, tmp_path):
    first, second = register_model(tmp_path), register_model(tmp_path)
    registry.set_registered_model_alias(MODEL_NAME, MODEL_ALIAS, first)
    with TestClient(app) as client:
        assert client.get("/v1/model").json()["version"] == 1

    registry.set_registered_model_alias(MODEL_NAME, MODEL_ALIAS, second)
    with TestClient(app) as client:  # restart
        assert client.get("/v1/model").json()["version"] == 2


def fallback_response() -> dict:
    bundled = json.loads(BUNDLE_INFO.read_text())
    return {
        "name": MODEL_NAME,
        "version": bundled["version"],
        "alias": None,
        "model_type": bundled["model_type"],
        "source": "fallback",
    }


def test_unreachable_registry_starts_quickly_with_fallback(monkeypatch, caplog):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    start = time.monotonic()
    with caplog.at_level(logging.WARNING), TestClient(app) as client:
        assert time.monotonic() - start < 10
        assert client.get("/health").json() == {
            "status": "ok",
            "model_source": "fallback",
        }
        assert client.get("/v1/model").json() == fallback_response()
    assert "FALLBACK" in caplog.text


def test_registry_without_champion_uses_fallback(registry, tmp_path):
    register_model(tmp_path)  # registered, but no alias set
    with TestClient(app) as client:
        assert client.get("/v1/model").json()["source"] == "fallback"


def test_no_tracking_uri_uses_fallback(monkeypatch):
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    with TestClient(app) as client:
        assert client.get("/v1/model").json() == fallback_response()


def test_bundled_model_detects_unusual_rows():
    detector = model_registry.load_bundled().detector
    row = {"operating_mode": "NORMAL", **dict(zip(SENSOR_DATA, [0.0] * 5))}
    assert detector.detect(row)[OUTPUT] is True
    assert detector.detect({**row, "operating_mode": "UNKNOWN"})[OUTPUT] is True


def test_no_registry_and_no_bundle_starts_without_model(monkeypatch, tmp_path):
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    monkeypatch.setattr(model_registry, "BUNDLE_INFO", tmp_path / "missing.json")
    with TestClient(app) as client:
        assert client.get("/health").json()["model_source"] == "none"
        assert client.get("/v1/model").status_code == 503
