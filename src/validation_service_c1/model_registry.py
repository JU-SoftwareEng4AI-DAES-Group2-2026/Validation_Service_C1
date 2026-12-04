"""Load the unusual-condition model: MLflow registry first, bundled copy second.

C1 loads ``models:/c1-unusual-condition@champion`` once at startup. The alias
is first resolved to a version number and that exact version is loaded, so the
version reported by ``GET /v1/model`` is the one in use, even if the alias moves
while the service runs. Moving the alias and restarting switches the model.

The registry is set with ``MLFLOW_TRACKING_URI``. If it is not set, cannot be
reached or has no champion, C1 loads the copy bundled in the package (N4) and
logs a warning; ``source`` is then ``"fallback"``. The bundle is refreshed from
the registry with ``tools/bundle_model.py``.
"""

import json
import logging
import os
from dataclasses import dataclass
from typing import Literal

import mlflow.pyfunc
from mlflow import MlflowClient

from validation_service_c1.unusual_condition import (
    BUNDLE_DIR,
    MODEL_PATH,
    UnusualConditionDetector,
)

MODEL_NAME = "c1-unusual-condition"
MODEL_ALIAS = "champion"
# Name, version and type of the bundled copy, written by tools/bundle_model.py.
BUNDLE_INFO = BUNDLE_DIR / "model.json"

# Fail fast at startup instead of MLflow's default retries with backoff,
# which can take minutes when the registry is down.
CLIENT_DEFAULTS = {
    "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0",
    "MLFLOW_HTTP_REQUEST_TIMEOUT": "5",
}

logger = logging.getLogger("uvicorn.error")


@dataclass(frozen=True)
class LoadedModel:
    """A loaded detector and where it came from."""

    detector: UnusualConditionDetector
    name: str
    version: int
    alias: str | None  # None for the fallback: it is not resolved from an alias
    model_type: str
    source: Literal["registry", "fallback"]

    def info(self) -> dict:
        """The body of ``GET /v1/model``."""
        return {
            "name": self.name,
            "version": self.version,
            "alias": self.alias,
            "model_type": self.model_type,
            "source": self.source,
        }


def load_champion() -> LoadedModel:
    """Load the champion version from the registry in ``MLFLOW_TRACKING_URI``.

    Raises:
        MlflowException: The registry is unreachable or has no champion.
        TypeError: The registered model is not an UnusualConditionDetector.
    """
    client = MlflowClient()
    version = client.get_model_version_by_alias(MODEL_NAME, MODEL_ALIAS)
    pyfunc_model = mlflow.pyfunc.load_model(f"models:/{MODEL_NAME}/{version.version}")
    # Use the detector itself rather than pyfunc predict(): predict() drops
    # columns outside the logged signature, such as the *_spike flags.
    detector = pyfunc_model.unwrap_python_model()
    if not isinstance(detector, UnusualConditionDetector):
        raise TypeError(f"Expected UnusualConditionDetector, got {type(detector)}")
    return LoadedModel(
        detector=detector.load(),
        name=MODEL_NAME,
        version=int(version.version),
        alias=MODEL_ALIAS,
        model_type=version.tags.get("model_type", "unknown"),
        source="registry",
    )


def load_bundled() -> LoadedModel:
    """Load the copy of the model bundled in the package."""
    info = json.loads(BUNDLE_INFO.read_text())
    return LoadedModel(
        detector=UnusualConditionDetector(MODEL_PATH).load(),
        name=info["name"],
        version=int(info["version"]),
        alias=None,
        model_type=info["model_type"],
        source="fallback",
    )


def load_from_registry() -> LoadedModel | None:
    """The champion from MLflow, or ``None`` (with the reason logged)."""
    tracking_uri = os.environ.get("MLFLOW_TRACKING_URI")
    if not tracking_uri:
        logger.warning("MLFLOW_TRACKING_URI is not set")
        return None
    for name, value in CLIENT_DEFAULTS.items():
        os.environ.setdefault(name, value)
    try:
        return load_champion()
    except Exception as exc:  # noqa: BLE001 - any failure means use the fallback
        logger.warning(
            "Could not load %s@%s from MLflow at %s: %s: %s",
            MODEL_NAME,
            MODEL_ALIAS,
            tracking_uri,
            type(exc).__name__,
            exc,
        )
        return None


def load_model() -> LoadedModel | None:
    """Load the model at startup: the registry's champion, else the bundled copy.

    Returns ``None`` only if the bundled copy cannot be loaded either.
    """
    model = load_from_registry()
    if model is not None:
        logger.info(
            "Loaded %s version %d (@%s, %s) from MLflow",
            model.name,
            model.version,
            model.alias,
            model.model_type,
        )
        return model
    try:
        model = load_bundled()
    except Exception:
        logger.exception("Could not load the bundled fallback model either")
        return None
    logger.warning(
        "Using the bundled FALLBACK model: %s version %d (%s)",
        model.name,
        model.version,
        model.model_type,
    )
    return model
