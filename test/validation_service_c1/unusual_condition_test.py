"""Tests for UnusualConditionDetector, using a small model fitted on synthetic data."""

from collections.abc import Sequence
from datetime import datetime

import joblib
import numpy as np
import pandas as pd
import polars as pl
import pytest
from sklearn.mixture import GaussianMixture

from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.unusual_condition import OUTPUT, UnusualConditionDetector

# One "hill" per mode, far apart from each other.
CENTRES = {
    "IDLE": [40.0, 1.0, 50.0, 500.0, 60.0],
    "NORMAL": [50.0, 3.0, 100.0, 1500.0, 210.0],
}


@pytest.fixture(scope="module")
def detector(tmp_path_factory) -> UnusualConditionDetector:
    """Fit a GMM per mode, saved in the same format as the notebook's joblib file."""
    rng = np.random.default_rng(0)
    groups = {}
    for mode, centre in CENTRES.items():
        X = rng.normal(centre, 1.0, size=(500, len(SENSOR_DATA)))
        gmm = GaussianMixture(random_state=42).fit(X)
        threshold = np.quantile(gmm.score_samples(X), 0.001)
        groups[(mode, "no_drift")] = {"gmm": gmm, "threshold": threshold, "n": 500}
    path = tmp_path_factory.mktemp("model") / "model.joblib"
    joblib.dump({"groups": groups}, path)
    return UnusualConditionDetector(path)


def row(mode: str, values: Sequence[float | None], **extra) -> dict:
    return {
        "timestamp": datetime(2024, 1, 1),
        "machine_id": "M001",
        "operating_mode": mode,
        **dict(zip(SENSOR_DATA, values)),
        **extra,
    }


def test_typical_row_is_not_unusual(detector):
    assert detector.detect(row("NORMAL", CENTRES["NORMAL"]))[OUTPUT] is False


def test_row_far_from_every_hill_is_unusual(detector):
    assert (
        detector.detect(row("NORMAL", [500.0, 50.0, 0.0, 9000.0, 0.0]))[OUTPUT] is True
    )


def test_row_matching_another_mode_is_unusual(detector):
    assert detector.detect(row("NORMAL", CENTRES["IDLE"]))[OUTPUT] is True


def test_unknown_mode_is_unusual(detector):
    assert detector.detect(row("OVERLOAD", CENTRES["NORMAL"]))[OUTPUT] is True


def test_missing_sensor_is_null(detector):
    values = [*CENTRES["NORMAL"][:-1], None]
    assert detector.detect(row("NORMAL", values))[OUTPUT] is None


def test_row_with_anomaly_flag_is_null(detector):
    flagged = row("NORMAL", CENTRES["NORMAL"], temperature_spike=True)
    assert detector.detect(flagged)[OUTPUT] is None


def test_chunk_keeps_order_and_columns(detector):
    chunk = [
        row("NORMAL", CENTRES["NORMAL"]),
        row("IDLE", CENTRES["NORMAL"]),
        row("IDLE", CENTRES["IDLE"]),
        row("NORMAL", [*CENTRES["NORMAL"][:-1], None]),
    ]
    out = detector.detect(chunk)
    assert [r[OUTPUT] for r in out] == [False, True, False, None]
    assert [r["operating_mode"] for r in out] == ["NORMAL", "IDLE", "IDLE", "NORMAL"]


def test_polars_and_pandas_input_return_same_type(detector):
    df = pl.from_dicts(
        [row("NORMAL", CENTRES["NORMAL"]), row("IDLE", CENTRES["NORMAL"])]
    )
    out = detector.detect(df)
    assert isinstance(out, pl.DataFrame)
    assert out[OUTPUT].to_list() == [False, True]

    pd_out = detector.predict(None, df.to_pandas())
    assert isinstance(pd_out, pd.DataFrame)
    assert pd_out[OUTPUT].tolist() == [False, True]
