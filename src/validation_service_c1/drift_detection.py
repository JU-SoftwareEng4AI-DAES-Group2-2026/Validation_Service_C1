"""Compare sensor distributions with Evidently's normalized Wasserstein distance.

Only ``SENSOR_DATA`` is monitored; metadata and ground-truth labels are ignored.
Rows with a null, NaN or infinite value in any sensor are excluded from each
dataset independently. This initial complete-row policy can bias the comparison
when missingness is systematic and does not detect changes in missingness itself.
"""

from dataclasses import dataclass, field

import polars as pl
from evidently import Report
from evidently.core.report import Snapshot
from evidently.presets import DataDriftPreset

from validation_service_c1.detect_and_impute import SENSOR_DATA

DRIFT_METHOD = "wasserstein"
SENSOR_DRIFT_THRESHOLD = 0.1
DATASET_DRIFT_THRESHOLD = 0.5
# A minimal observation guard, not a guarantee of statistical reliability.
MIN_VALID_OBSERVATIONS = 2


@dataclass(frozen=True)
class SensorDriftResult:
    """One sensor's normalized distance and the configuration used to judge it."""

    drift_score: float
    method: str
    threshold: float
    drift_detected: bool


@dataclass(frozen=True)
class DriftResult:
    """Sensor and dataset drift, valid-row sample sizes, and the original report.

    ``report`` is the Evidently snapshot returned by ``Report.run``. It retains
    ``save_html``, ``save_json`` and ``json`` for later export.
    """

    sensors: dict[str, SensorDriftResult]
    dataset_drift: bool
    number_of_drifted_sensors: int
    share_of_drifted_sensors: float
    dataset_drift_threshold: float
    reference_sample_size: int
    current_sample_size: int
    report: Snapshot = field(repr=False, compare=False)


def _prepare_sensor_data(df: pl.DataFrame, name: str) -> pl.DataFrame:
    """Validate the schema and retain only complete, finite sensor rows."""
    missing = [sensor for sensor in SENSOR_DATA if sensor not in df.columns]
    if missing:
        raise ValueError(f"{name} dataset is missing required sensor columns: {missing}")
    if df.is_empty():
        raise ValueError(f"{name} dataset is empty")

    non_numeric = [sensor for sensor in SENSOR_DATA if not df.schema[sensor].is_numeric()]
    if non_numeric:
        raise ValueError(f"{name} sensor columns must be numerical: {non_numeric}")

    # Float64 also prevents small-cardinality integer sensors from being inferred
    # as categorical by Evidently. All preparation remains in Polars.
    sensors = df.select(pl.col(SENSOR_DATA).cast(pl.Float64))
    valid = sensors.filter(pl.all_horizontal(pl.all().is_not_null() & pl.all().is_finite()))
    if valid.height < MIN_VALID_OBSERVATIONS:
        raise ValueError(
            f"{name} dataset requires at least {MIN_VALID_OBSERVATIONS} valid observations "
            f"after excluding invalid sensor rows; got {valid.height} of {df.height}"
        )
    return valid


def detect_drift(reference: pl.DataFrame, current: pl.DataFrame) -> DriftResult:
    """Compare reference and current sensor distributions without modifying inputs.

    Args:
        reference: Baseline observations containing every numerical sensor in
            ``SENSOR_DATA``. Additional columns are ignored.
        current: Observations to compare, with the same sensor requirements.

    Returns:
        Per-sensor scores and configuration from Evidently's ``ValueDrift``
        metrics, plus the count and share from its ``DriftedColumnsCount`` metric.
        A sensor drifts at distance >= 0.1; the dataset drifts at share >= 0.5
        (at least three of the five sensors). Sample sizes count retained rows.
        The original report snapshot is included for later HTML/JSON export.

    Raises:
        ValueError: If either dataset lacks sensors, has non-numerical sensors,
            is empty, or retains fewer than two valid observations. Two is a
            minimal guard only; callers must choose representative sample sizes.

    Null, NaN and infinite sensor values cause the entire row to be excluded.
    No imputation, machine grouping or operating-mode grouping is performed.
    """
    reference_sensors = _prepare_sensor_data(reference, "reference")
    current_sensors = _prepare_sensor_data(current, "current")

    # These are the DataDriftPreset parameter names in Evidently 0.7.23.
    report = Report(
        [
            DataDriftPreset(
                columns=SENSOR_DATA,
                method=DRIFT_METHOD,
                threshold=SENSOR_DRIFT_THRESHOLD,
                drift_share=DATASET_DRIFT_THRESHOLD,
            )
        ]
    ).run(
        reference_data=reference_sensors.to_pandas(),
        current_data=current_sensors.to_pandas(),
    )

    # Use the public snapshot dictionary, matching metric types and column names
    # rather than depending on metric ordering or generated metric IDs.
    metrics = report.dict()["metrics"]
    sensor_metrics = {
        metric["config"]["column"]: metric for metric in metrics if metric["config"]["type"].endswith(":ValueDrift")
    }
    sensors = {}
    for sensor in SENSOR_DATA:
        metric = sensor_metrics[sensor]
        score = float(metric["value"])
        threshold = float(metric["config"]["threshold"])
        sensors[sensor] = SensorDriftResult(
            drift_score=score,
            method=metric["config"]["method"],
            threshold=threshold,
            # Evidently's normalized Wasserstein test uses an inclusive bound.
            drift_detected=score >= threshold,
        )

    dataset_metric = next(metric for metric in metrics if metric["config"]["type"].endswith(":DriftedColumnsCount"))
    count = int(dataset_metric["value"]["count"])
    share = float(dataset_metric["value"]["share"])
    dataset_threshold = float(dataset_metric["config"]["drift_share"])
    return DriftResult(
        sensors=sensors,
        dataset_drift=share >= dataset_threshold,
        number_of_drifted_sensors=count,
        share_of_drifted_sensors=share,
        dataset_drift_threshold=dataset_threshold,
        reference_sample_size=reference_sensors.height,
        current_sample_size=current_sensors.height,
        report=report,
    )
