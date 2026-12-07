"""Deterministic drift tests against the installed Evidently integration."""

import json
from pathlib import Path

import polars as pl
import pytest

from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.drift_detection import detect_drift


@pytest.fixture
def reference() -> pl.DataFrame:
    """Fixed, non-constant distributions at different sensor scales."""
    return pl.DataFrame({sensor: [float(i * (k + 1)) for i in range(100)] for k, sensor in enumerate(SENSOR_DATA)})


def test_identical_distributions_have_no_drift(reference: pl.DataFrame) -> None:
    """Row order does not affect scores, and every sensor reports its settings."""
    result = detect_drift(reference, reference.reverse())

    assert list(result.sensors) == SENSOR_DATA
    for sensor in result.sensors.values():
        assert sensor.drift_score == pytest.approx(0.0)
        assert sensor.method == "wasserstein"
        assert sensor.threshold == 0.1
        assert sensor.drift_detected is False
    assert result.dataset_drift is False
    assert result.number_of_drifted_sensors == 0
    assert result.share_of_drifted_sensors == 0.0
    assert result.dataset_drift_threshold == 0.5
    assert result.reference_sample_size == reference.height
    assert result.current_sample_size == reference.height


@pytest.mark.parametrize("shifted_count", [1, 2, 3, 5])
def test_substantial_sensor_shifts(reference: pl.DataFrame, shifted_count: int) -> None:
    """One/two sensors drift individually; three or more also flag the dataset."""
    shifted_sensors = SENSOR_DATA[:shifted_count]
    current = reference.with_columns(pl.col(shifted_sensors) + 1000.0)
    original_reference = reference.clone()
    original_current = current.clone()

    result = detect_drift(reference, current)

    for name, sensor in result.sensors.items():
        assert sensor.drift_detected is (name in shifted_sensors)
        if name in shifted_sensors:
            # A pure translation's Wasserstein distance is the translation size,
            # normalized by the population standard deviation of the reference.
            reference_std = reference[name].std(ddof=0)
            assert isinstance(reference_std, float)
            assert sensor.drift_score == pytest.approx(1000.0 / reference_std)
        else:
            assert sensor.drift_score == pytest.approx(0.0)
    assert result.number_of_drifted_sensors == shifted_count
    assert result.share_of_drifted_sensors == pytest.approx(shifted_count / 5)
    assert result.dataset_drift is (shifted_count >= 3)
    assert reference.equals(original_reference)
    assert current.equals(original_current)


@pytest.mark.parametrize("dataset", ["reference", "current"])
def test_missing_required_columns(reference: pl.DataFrame, dataset: str) -> None:
    """Missing sensors fail before the report runs and name the affected input."""
    inputs = {"reference": reference, "current": reference}
    inputs[dataset] = reference.drop("temperature", "rpm")

    with pytest.raises(ValueError, match=rf"{dataset}.*missing.*temperature.*rpm"):
        detect_drift(**inputs)


@pytest.mark.parametrize("dataset", ["reference", "current"])
@pytest.mark.parametrize("dtype", [pl.String, pl.Boolean, pl.Date])
def test_non_numerical_sensors_are_rejected(reference: pl.DataFrame, dataset: str, dtype: pl.DataType) -> None:
    """Strings (even numeric strings), booleans and dates are not sensors."""
    inputs = {"reference": reference, "current": reference}
    inputs[dataset] = reference.with_columns(pl.col("temperature").cast(dtype))

    with pytest.raises(ValueError, match=rf"{dataset}.*numerical.*temperature"):
        detect_drift(**inputs)


@pytest.mark.parametrize("dataset", ["reference", "current"])
def test_empty_datasets(reference: pl.DataFrame, dataset: str) -> None:
    """Even a correctly typed empty frame must be rejected explicitly."""
    inputs = {"reference": reference, "current": reference}
    inputs[dataset] = reference.head(0)

    with pytest.raises(ValueError, match=rf"{dataset} dataset is empty"):
        detect_drift(**inputs)


@pytest.mark.parametrize("dataset", ["reference", "current"])
@pytest.mark.parametrize("valid_rows", [0, 1])
def test_insufficient_valid_observations(reference: pl.DataFrame, dataset: str, valid_rows: int) -> None:
    """The minimum applies after invalid rows are removed from either dataset."""
    invalid_row = reference.head(1).with_columns(temperature=pl.lit(None, dtype=pl.Float64))
    inputs = {"reference": reference, "current": reference}
    inputs[dataset] = pl.concat([reference.head(valid_rows), invalid_row])

    with pytest.raises(ValueError, match=rf"{dataset}.*at least 2 valid observations.*got {valid_rows}"):
        detect_drift(**inputs)


@pytest.mark.parametrize("dataset", ["reference", "current"])
def test_single_observation_is_rejected(reference: pl.DataFrame, dataset: str) -> None:
    """One complete row is still insufficient."""
    inputs = {"reference": reference, "current": reference}
    inputs[dataset] = reference.head(1)

    with pytest.raises(ValueError, match=rf"{dataset}.*at least 2 valid observations.*got 1"):
        detect_drift(**inputs)


def test_invalid_sensor_rows_are_excluded_from_both_datasets(reference: pl.DataFrame) -> None:
    """Null, NaN and both infinities remove whole rows, including other sensors."""
    invalid_rows = []
    for sensor in SENSOR_DATA:
        for value in (None, float("nan"), float("inf"), -float("inf")):
            # The other sensor values would cause drift if these rows survived.
            invalid_rows.append(
                pl.DataFrame({name: [1000000.0] for name in SENSOR_DATA}).with_columns(
                    pl.lit(value, dtype=pl.Float64).alias(sensor)
                )
            )
    dirty_reference = pl.concat([reference, *invalid_rows])
    dirty_current = pl.concat([reference.reverse(), *invalid_rows, *invalid_rows])

    result = detect_drift(dirty_reference, dirty_current)

    assert result.reference_sample_size == reference.height
    assert result.current_sample_size == reference.height
    assert result.number_of_drifted_sensors == 0
    assert result.dataset_drift is False
    assert all(sensor.drift_score == pytest.approx(0.0) for sensor in result.sensors.values())
    assert dirty_reference.height == reference.height + 20
    assert dirty_current.height == reference.height + 40


def test_metadata_and_ground_truth_are_ignored(reference: pl.DataFrame) -> None:
    """Conflicting labels, extra numeric columns and invalid metadata never enter the report."""
    reference_metadata = reference.with_columns(
        machine_id=pl.lit("M001"),
        operating_mode=pl.lit("NORMAL"),
        concept_drift_active=pl.lit(False),
        anomaly=pl.lit(False),
        anomaly_type=pl.lit(None, dtype=pl.String),
        extra_measurement=pl.lit(float("nan")),
    )
    current_metadata = reference.with_columns(
        machine_id=pl.lit("M020"),
        operating_mode=pl.lit("HIGH_LOAD"),
        concept_drift_active=pl.lit(True),
        anomaly=pl.lit(True),
        anomaly_type=pl.lit("sensor_spike"),
        extra_measurement=pl.lit(1000000.0),
    )

    result = detect_drift(reference_metadata, current_metadata)

    assert result.dataset_drift is False
    assert result.reference_sample_size == reference.height
    assert result.current_sample_size == reference.height
    metrics = result.report.dict()["metrics"]
    assert len(metrics) == 1 + len(SENSOR_DATA)
    assert metrics[0]["config"]["columns"] == SENSOR_DATA
    assert {metric["config"]["column"] for metric in metrics[1:]} == set(SENSOR_DATA)


def test_small_integer_datasets_are_treated_as_numerical() -> None:
    """Two integer readings remain valid numerical inputs, despite low cardinality."""
    reference = pl.DataFrame({sensor: [1, 2] for sensor in SENSOR_DATA})

    result = detect_drift(reference, reference)

    assert result.reference_sample_size == 2
    assert result.current_sample_size == 2
    assert result.dataset_drift is False
    assert all(sensor.method == "wasserstein" for sensor in result.sensors.values())


def test_sensor_drift_threshold_is_inclusive() -> None:
    """Constant references use Evidently's 0.001 normalization floor."""
    reference = pl.DataFrame({sensor: [0.0] * 4 for sensor in SENSOR_DATA})
    current = reference.with_columns(temperature=pl.lit(0.0001))

    result = detect_drift(reference, current)

    assert result.sensors["temperature"].drift_score == 0.1
    assert result.sensors["temperature"].drift_detected is True
    assert result.number_of_drifted_sensors == 1
    assert result.share_of_drifted_sensors == 0.2
    assert result.dataset_drift is False


def test_retained_report_exports_html_and_json(reference: pl.DataFrame, tmp_path: Path) -> None:
    """The original Evidently snapshot can be exported without rerunning detection."""
    result = detect_drift(reference, reference.with_columns(pl.col("temperature") + 1000.0))
    html_path = tmp_path / "drift.html"
    json_path = tmp_path / "drift.json"

    result.report.save_html(str(html_path))
    result.report.save_json(str(json_path))

    assert "<html" in html_path.read_text(encoding="utf-8").lower()
    exported = json.loads(json_path.read_text(encoding="utf-8"))
    assert exported == json.loads(result.report.json())
    sensor_metrics = {metric["config"].get("column"): metric for metric in exported["metrics"]}
    for name, sensor in result.sensors.items():
        metric = sensor_metrics[name]
        assert sensor.drift_score == metric["value"]
        assert sensor.method == metric["config"]["method"]
        assert sensor.threshold == metric["config"]["threshold"]
