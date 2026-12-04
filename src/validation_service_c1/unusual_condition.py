"""Detect unusual operating conditions with the trained Gaussian-mixture model.

The model file (``unusual-condition-v1.joblib``, written by
``modeling/modeling.ipynb``) holds one fitted ``GaussianMixture`` and a
log-likelihood threshold per (operating mode, drift group). A row is usual if
it lies above the threshold of at least one group of its own operating mode.

``UnusualConditionDetector`` adds an ``unusual_operating_condition`` column:

* ``True``  - outside every group of its mode, or the mode is unknown.
* ``False`` - inside at least one group of its mode.
* ``None``  - not evaluated: a sensor is missing, or the row carries a
  ``<sensor>_frozen`` / ``_spike`` / ``_imputed`` flag that is true.

Usage::

    detector = UnusualConditionDetector()
    detector.detect(df)       # polars or pandas DataFrame -> same type
    detector.detect(record)   # one row as a dict -> dict
    detector.detect(records) # a chunk as a list of dicts -> list of dicts

It is also an MLflow pyfunc model; ``predict`` takes and returns a pandas
DataFrame.
"""

from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import polars as pl
from mlflow.pyfunc.model import PythonModel

from validation_service_c1.detect_and_impute import MODE, SENSOR_DATA

# The bundled copy of the champion model, shipped inside the package (N4).
BUNDLE_DIR = Path(__file__).resolve().parent / "bundled_model"
MODEL_PATH = BUNDLE_DIR / "model.joblib"
OUTPUT = "unusual_operating_condition"
# Boolean columns from earlier steps that mark a row's readings as unreliable.
ANOMALY_SUFFIXES = ("_frozen", "_spike", "_imputed")


class UnusualConditionDetector(PythonModel):
    """Flag rows whose sensor readings do not fit their operating mode."""

    def __init__(self, model_path: str | Path = MODEL_PATH):
        self.model_path = Path(model_path)
        self._groups: dict[str, list[tuple[Any, float]]] | None = None

    def load_context(self, context) -> None:
        """MLflow: use the joblib file logged as the ``model`` artifact."""
        self.model_path = Path(context.artifacts["model"])
        self._groups = None

    def predict(self, context, model_input: pd.DataFrame, params=None) -> pd.DataFrame:
        """MLflow: return ``model_input`` with the output column added."""
        return self._add_column(pl.from_pandas(model_input)).to_pandas()

    def detect(self, data):
        """Add the output column to a DataFrame, a row (dict) or a chunk (list of dicts).

        Not ``__call__``: MLflow would then log the object as a plain function
        and never call ``load_context``.
        """
        if isinstance(data, pl.DataFrame):
            return self._add_column(data)
        if isinstance(data, pd.DataFrame):
            return self._add_column(pl.from_pandas(data)).to_pandas()
        if isinstance(data, dict):
            return self._add_column(pl.from_dicts([data])).row(0, named=True)
        if isinstance(data, list):
            return self._add_column(pl.from_dicts(data)).to_dicts()
        raise TypeError(f"Unsupported input type: {type(data).__name__}")

    def load(self) -> "UnusualConditionDetector":
        """Read the model file now instead of on first use; returns ``self``."""
        self._groups_by_mode()
        return self

    def _groups_by_mode(self) -> dict[str, list[tuple[Any, float]]]:
        """Load the model file once: {mode: [(gmm, threshold), ...]}."""
        if self._groups is None:
            groups: dict[str, list[tuple[Any, float]]] = {}
            for (mode, _drift_group), g in joblib.load(self.model_path)[
                "groups"
            ].items():
                groups.setdefault(mode, []).append((g["gmm"], g["threshold"]))
            self._groups = groups
        return self._groups

    def _add_column(self, df: pl.DataFrame) -> pl.DataFrame:
        sensors = pl.col(SENSOR_DATA).cast(pl.Float64)
        anomaly_flags = [
            pl.col(c).fill_null(False)
            for c, dtype in df.schema.items()
            if c.endswith(ANOMALY_SUFFIXES) and dtype == pl.Boolean
        ]
        skip = (
            df.select(
                pl.any_horizontal(sensors.fill_nan(None).is_null(), *anomaly_flags)
            )
            .to_series()
            .to_numpy()
        )

        X = df.select(sensors).to_numpy()
        modes = df[MODE].cast(pl.String).to_numpy()
        unusual = np.ones(df.height, dtype=bool)  # unknown mode -> unusual
        for mode, groups in self._groups_by_mode().items():
            rows = (modes == mode) & ~skip
            if rows.any():
                usual = np.zeros(rows.sum(), dtype=bool)
                for gmm, threshold in groups:
                    usual |= gmm.score_samples(X[rows]) >= threshold
                unusual[rows] = ~usual

        result = pl.Series(OUTPUT, unusual).zip_with(
            pl.Series(~skip), pl.Series([None] * df.height, dtype=pl.Boolean)
        )
        return df.with_columns(result)
