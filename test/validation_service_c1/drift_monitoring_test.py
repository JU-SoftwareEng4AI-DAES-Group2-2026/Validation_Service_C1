"""Monitoring-window tests with synthetic hourly readings and real export checks."""

import importlib.util
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest

from validation_service_c1 import drift_monitoring as monitoring
from validation_service_c1.detect_and_impute import MACHINE, MODE, SENSOR_DATA
from validation_service_c1.drift_detection import DriftResult
from validation_service_c1.drift_monitoring import (
    INPUT_COLUMNS,
    OPERATING_MODES,
    MonitoringComparison,
    MonitoringConfig,
    monitor_drift,
)

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "drift_check.py"
spec = importlib.util.spec_from_file_location("drift_check", SCRIPT)
if spec is None or spec.loader is None:
    raise ImportError(f"Could not load module from {SCRIPT}")
drift_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift_check)

START = datetime(2024, 1, 1)
HOUR = timedelta(hours=1)


@pytest.fixture
def config() -> MonitoringConfig:
    return MonitoringConfig(START, START + timedelta(days=1), START + timedelta(days=4), timedelta(days=1), 2)


@pytest.fixture
def data() -> pl.DataFrame:
    """Six days, including context and future rows; values never freeze or spike."""
    return pl.DataFrame(
        {
            "timestamp": [START + i * HOUR for i in range(144)],
            MACHINE: ["a"] * 144,
            MODE: ["NORMAL" if i % 2 == 0 else "IDLE" for i in range(144)],
            "temperature": [50.0 + i / 100 for i in range(144)],
            "vibration": [2.0 + i / 1000 for i in range(144)],
            "pressure": [100.0 + i / 100 for i in range(144)],
            "rpm": [1500.0 + i for i in range(144)],
            "power": [200.0 + i / 100 for i in range(144)],
        }
    )


@pytest.fixture
def detector(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Isolate orchestration from statistics, which have their own integration tests."""
    detector = Mock(return_value=Mock(spec=DriftResult, dataset_drift=False))
    monkeypatch.setattr(monitoring, "detect_drift", detector)
    return detector


def overall(results: list[MonitoringComparison], comparison: str = "fixed") -> MonitoringComparison:
    return next(row for row in results if row.comparison_type == comparison and row.operating_mode is None)


def test_window_boundaries_and_correct_references(data: pl.DataFrame, config: MonitoringConfig, detector: Mock) -> None:
    """Exact-start rows are included; exact-end rows belong to the next interval."""
    results = monitor_drift(data, config)
    fixed = overall(results)
    adjacent = overall(results, "adjacent")
    assert fixed.reference.start == START
    assert fixed.reference.end == START + 24 * HOUR
    assert adjacent.reference.start == START + 48 * HOUR
    assert adjacent.reference.end == START + 72 * HOUR
    assert fixed.current.start == START + 72 * HOUR
    assert fixed.current.end == START + 96 * HOUR
    assert fixed.reference.valid_rows == adjacent.reference.valid_rows == fixed.current.valid_rows == 24
    fixed_reference, current = detector.call_args_list[0].args
    adjacent_reference, adjacent_current = detector.call_args_list[3].args
    assert fixed_reference.equals(data.slice(0, 24).select(SENSOR_DATA))
    assert adjacent_reference.equals(data.slice(48, 24).select(SENSOR_DATA))
    assert current.equals(data.slice(72, 24).select(SENSOR_DATA))
    assert adjacent_current.equals(current)


def test_future_rows_cannot_change_cleaning_or_detector_inputs(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock
) -> None:
    """A future continuation must not turn a final two-value run into a frozen run."""
    data = data.with_columns(
        pl.when(pl.col("timestamp").is_between(START + 94 * HOUR, START + 96 * HOUR))
        .then(1600.0)
        .otherwise(pl.col("rpm"))
        .alias("rpm"),
        pl.when(pl.col("timestamp") >= config.current_end)
        .then(pl.lit("FUTURE_UNKNOWN_MODE"))
        .otherwise(pl.col(MODE))
        .alias(MODE),
    )
    results = monitor_drift(data, config)
    inputs = [(call.args[0].clone(), call.args[1].clone()) for call in detector.call_args_list]
    detector.reset_mock()
    truncated = monitor_drift(data.filter(pl.col("timestamp") < config.current_end), config)
    assert [(row.reference, row.current) for row in results] == [(row.reference, row.current) for row in truncated]
    assert overall(results).current.valid_rows == 24
    for (reference, current), call in zip(inputs, detector.call_args_list, strict=True):
        assert call.args[0].equals(reference)
        assert call.args[1].equals(current)


@pytest.mark.parametrize("boundary,comparison", [(24, "fixed"), (72, "adjacent")])
def test_reference_cleaning_never_uses_later_windows(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock, boundary: int, comparison: str
) -> None:
    """Cleaning a reference is frozen at its own end, not the monitoring cutoff."""
    data = data.with_columns(
        pl.when(pl.col("timestamp").is_between(START + (boundary - 2) * HOUR, START + boundary * HOUR))
        .then(1600.0)
        .otherwise(pl.col("rpm"))
        .alias("rpm")
    )
    result = overall(monitor_drift(data, config), comparison)
    assert result.reference.excluded_corrupted_rows == 0
    assert result.reference.valid_rows == 24


def test_context_before_window_is_preserved(data: pl.DataFrame, config: MonitoringConfig, detector: Mock) -> None:
    """A three-value frozen run straddling the adjacent start flags its first two rows."""
    data = data.with_columns(
        pl.when(pl.col("timestamp").is_between(START + 47 * HOUR, START + 49 * HOUR))
        .then(1600.0)
        .otherwise(pl.col("rpm"))
        .alias("rpm")
    )
    result = overall(monitor_drift(data, config), "adjacent")
    assert result.reference.excluded_corrupted_rows == 2
    assert result.reference.valid_rows == 22


def test_cleaning_is_ordered_per_machine(data: pl.DataFrame, config: MonitoringConfig, detector: Mock) -> None:
    mixed = pl.concat([data, data.with_columns(pl.lit("b").alias(MACHINE))])
    first = monitor_drift(mixed, config)
    inputs = [(call.args[0].clone(), call.args[1].clone()) for call in detector.call_args_list]
    detector.reset_mock()
    second = monitor_drift(mixed.reverse(), config)
    assert [(row.reference, row.current) for row in first] == [(row.reference, row.current) for row in second]
    for (reference, current), call in zip(inputs, detector.call_args_list, strict=True):
        assert reference.equals(call.args[0])
        assert current.equals(call.args[1])


def test_mode_filtering_and_absent_modes(data: pl.DataFrame, config: MonitoringConfig, detector: Mock) -> None:
    results = monitor_drift(data, config)
    assert len(results) == 10
    assert detector.call_count == 6
    for comparison in ("fixed", "adjacent"):
        rows = [row for row in results if row.comparison_type == comparison]
        assert {row.operating_mode for row in rows} == {None, *OPERATING_MODES}
        for row in rows:
            if row.operating_mode in ("HIGH_LOAD", "OVERLOAD"):
                assert row.status == "skipped"
                assert row.result is None
                assert row.reference.valid_rows == row.current.valid_rows == 0
                assert row.skip_reason and "0 valid observations" in row.skip_reason
            elif row.operating_mode:
                assert row.reference.valid_rows == row.current.valid_rows == 12
    # Call order: overall, IDLE, NORMAL, repeated for each reference type.
    idle_reference, idle_current = detector.call_args_list[1].args
    assert idle_reference.equals(data.slice(0, 24).filter(pl.col(MODE) == "IDLE").select(SENSOR_DATA))
    assert idle_current.equals(data.slice(72, 24).filter(pl.col(MODE) == "IDLE").select(SENSOR_DATA))


def test_corrupt_and_invalid_exclusions_are_disjoint(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock
) -> None:
    replacements = {
        "temperature": {72: None, 77: 1500.0, 78: 1500.0},
        "vibration": {73: float("nan")},
        "pressure": {74: float("inf")},
        "rpm": {75: -float("inf")},
        "power": {76: float("inf"), 78: None},
    }
    for sensor, values in replacements.items():
        readings = data[sensor].to_list()
        for index, value in values.items():
            readings[index] = value
        data = data.with_columns(pl.Series(sensor, readings, dtype=pl.Float64))
    result = overall(monitor_drift(data, config))
    assert result.current.original_rows == 24
    # Existing spike rules also flag these four non-finite readings. The
    # remaining null is excluded afterwards, without counting any row twice.
    assert result.current.excluded_corrupted_rows == 6
    assert result.current.excluded_invalid_rows == 1
    assert result.current.valid_rows == 17
    for call in detector.call_args_list:
        for frame in call.args:
            assert frame.columns == SENSOR_DATA
            assert frame.select(pl.all_horizontal(pl.all().is_not_null() & pl.all().is_finite()).all()).item()


@pytest.mark.parametrize("minimum,evaluated", [(24, True), (25, False), (100, False)])
def test_configurable_minimum_is_inclusive(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock, minimum: int, evaluated: bool
) -> None:
    result = overall(monitor_drift(data, replace(config, min_observations=minimum)))
    assert (result.result is not None) is evaluated
    assert result.status == ("no_drift" if evaluated else "skipped")
    if not evaluated:
        assert result.skip_reason and f"requires {minimum}" in result.skip_reason


def test_default_minimum_is_100() -> None:
    config = MonitoringConfig(START, START + timedelta(days=1), START + timedelta(days=20))
    assert config.min_observations == 100


@pytest.mark.parametrize("which", ["reference_start", "current_end", "adjacent_end"])
def test_incomplete_outer_coverage_skips_even_with_enough_samples(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock, which: str
) -> None:
    if which == "reference_start":
        data = data.filter(pl.col("timestamp") != START)
        result = overall(monitor_drift(data, config))
    elif which == "current_end":
        data = data.filter(~pl.col("timestamp").is_between(START + 94 * HOUR, config.current_end, closed="left"))
        result = overall(monitor_drift(data, config))
    else:
        data = data.filter(~pl.col("timestamp").is_between(START + 70 * HOUR, START + 72 * HOUR, closed="left"))
        result = overall(monitor_drift(data, config), "adjacent")
    assert result.status == "skipped"
    assert result.skip_reason and "historical coverage" in result.skip_reason
    assert result.reference.valid_rows >= 2 and result.current.valid_rows >= 2


@pytest.mark.parametrize("empty_all", [False, True])
def test_empty_windows_are_skipped(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock, empty_all: bool
) -> None:
    empty = data.head(0) if empty_all else data.filter(pl.col("timestamp") < START + 72 * HOUR)
    results = monitor_drift(empty, config)
    assert all(row.status == "skipped" and row.result is None for row in results)
    assert all(row.current.valid_rows == 0 for row in results)
    detector.assert_not_called()


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"reference_start": START + 24 * HOUR}, "reference_start"),
        ({"reference_end": START + 73 * HOUR}, "current window start"),
        ({"window_length": timedelta(0)}, "window_length"),
        ({"window_length": -HOUR}, "window_length"),
        ({"min_observations": 1}, "min_observations"),
        ({"min_observations": True}, "min_observations"),
        ({"min_observations": 2.5}, "min_observations"),
        ({"expected_interval": timedelta(0)}, "expected_interval"),
        ({"expected_interval": timedelta(days=2)}, "expected_interval"),
    ],
)
def test_invalid_configuration(config: MonitoringConfig, changes: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        replace(config, **changes)


def test_aware_timestamps_and_configuration_use_utc(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock
) -> None:
    aware = data.with_columns(pl.col("timestamp").dt.replace_time_zone("UTC").dt.convert_time_zone("Europe/Stockholm"))
    aware_config = replace(
        config,
        reference_start=config.reference_start.replace(tzinfo=UTC),
        reference_end=config.reference_end.replace(tzinfo=UTC),
        current_end=config.current_end.replace(tzinfo=UTC),
    )
    assert aware_config == config
    first = monitor_drift(data, config)
    second = monitor_drift(aware, aware_config)
    assert [(row.reference, row.current) for row in first] == [(row.reference, row.current) for row in second]


@pytest.mark.parametrize("column", ["timestamp", MACHINE, MODE, "temperature"])
def test_missing_required_columns(data: pl.DataFrame, config: MonitoringConfig, column: str) -> None:
    with pytest.raises(ValueError, match=column):
        monitor_drift(data.drop(column), config)


@pytest.mark.parametrize("issue", ["timestamp_dtype", "null_timestamp", "sensor_dtype", "mode", "machine", "duplicate"])
def test_invalid_input(data: pl.DataFrame, config: MonitoringConfig, issue: str) -> None:
    if issue == "timestamp_dtype":
        data = data.with_columns(pl.col("timestamp").cast(pl.String))
    elif issue == "null_timestamp":
        data = data.with_columns(pl.lit(None, dtype=pl.Datetime).alias("timestamp"))
    elif issue == "sensor_dtype":
        data = data.with_columns(pl.col("temperature").cast(pl.String))
    elif issue == "mode":
        data = data.with_columns(pl.lit("UNKNOWN").alias(MODE))
    elif issue == "machine":
        data = data.with_columns(pl.lit(None, dtype=pl.String).alias(MACHINE))
    else:
        data = pl.concat([data, data.head(1)])
    with pytest.raises((ValueError, TypeError)):
        monitor_drift(data, config)


def test_metadata_and_labels_do_not_affect_preparation(
    data: pl.DataFrame, config: MonitoringConfig, detector: Mock
) -> None:
    annotated = data.with_columns(
        concept_drift_active=pl.lit(True),
        anomaly=pl.lit(True),
        anomaly_type=pl.lit("sensor_spike"),
        unrelated=pl.lit(float("nan")),
        _corrupted=pl.lit(True),
        _invalid=pl.lit(True),
    )
    original = annotated.clone()
    first = monitor_drift(data, config)
    second = monitor_drift(annotated, config)
    assert [(row.reference, row.current) for row in first] == [(row.reference, row.current) for row in second]
    assert annotated.equals(original)
    assert all(frame.columns == SENSOR_DATA for call in detector.call_args_list for frame in call.args)


def test_cli_generates_real_reports_and_summary(
    data: pl.DataFrame,
    config: MonitoringConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise Parquet selection, the real detector, and HTML/JSON exports together."""
    path = tmp_path / "input.parquet"
    data.with_columns(concept_drift_active=pl.lit(True), anomaly=pl.lit(True)).write_parquet(path)
    reader = Mock(wraps=pl.read_parquet)
    monkeypatch.setattr(drift_check.pl, "read_parquet", reader)
    output = tmp_path / "reports"
    drift_check.main(
        [
            "--end-date",
            config.current_end.isoformat(),
            "--parquet-path",
            str(path),
            "--reference-start",
            config.reference_start.isoformat(),
            "--reference-end",
            config.reference_end.isoformat(),
            "--window-days",
            "1",
            "--min-observations",
            "2",
            "--output-dir",
            str(output),
        ]
    )
    reader.assert_called_once_with(path, columns=INPUT_COLUMNS)
    (run_dir,) = output.iterdir()
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert len(summary["comparisons"]) == 10
    assert summary["config"]["method"] == "wasserstein"
    assert summary["config"]["sensor_threshold"] == 0.1
    assert summary["config"]["dataset_share_threshold"] == 0.5
    assert summary["config"]["timezone"] == "UTC"
    assert len(list(run_dir.glob("*.html"))) == 6
    assert len(list(run_dir.glob("*.json"))) == 7
    for row in summary["comparisons"]:
        if row["status"] == "skipped":
            assert row["dataset_drift"] is None
            assert row["reports"] is None
            assert row["skip_reason"]
            assert all(
                sensor["drift_score"] is None and sensor["drift_detected"] is None for sensor in row["sensors"].values()
            )
        else:
            assert "<html" in (run_dir / row["reports"]["html"]).read_text(encoding="utf-8").lower()
            exported = json.loads((run_dir / row["reports"]["json"]).read_text(encoding="utf-8"))
            assert len(exported["metrics"]) == 6
            assert row["reference"]["valid_rows"] >= 2
            assert row["current"]["valid_rows"] >= 2
    terminal = capsys.readouterr().out
    assert "adjacent" in terminal and "fixed" in terminal and "skipped" in terminal
    assert "concept_drift_active" not in (run_dir / "summary.json").read_text(encoding="utf-8")


def test_report_directories_cannot_overwrite_runs(data: pl.DataFrame, config: MonitoringConfig, tmp_path: Path) -> None:
    """Repeated configurations and different cutoffs always get separate directories."""
    config = replace(config, min_observations=100)
    results = monitor_drift(data, config)
    first = drift_check.write_reports(results, config, tmp_path)
    second = drift_check.write_reports(results, config, tmp_path)
    later_config = replace(config, current_end=config.current_end + timedelta(days=1))
    third = drift_check.write_reports(monitor_drift(data, later_config), later_config, tmp_path)
    assert len({first, second, third}) == 3
    assert all((directory / "summary.json").exists() for directory in (first, second, third))
    assert f"end_{config.current_end:%Y%m%dT%H%M%S%f}" in first.name
    assert f"end_{later_config.current_end:%Y%m%dT%H%M%S%f}" in third.name


@pytest.mark.parametrize(
    "option,value", [("--window-days", "0"), ("--min-observations", "1"), ("--window-days", "nan")]
)
def test_cli_rejects_bad_config_before_reading(option: str, value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = Mock()
    monkeypatch.setattr(drift_check.pl, "read_parquet", reader)
    with pytest.raises(SystemExit) as exc:
        drift_check.main(["--end-date", "2014-08-09", option, value])
    assert exc.value.code == 2
    reader.assert_not_called()
