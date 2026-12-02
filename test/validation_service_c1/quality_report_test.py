from datetime import UTC, datetime, timezone

import pytest

from validation_service_c1.quality_report import (
    aggregate_quality_metrics,
    extract_quality_issues,
    generate_quality_report,
)


@pytest.fixture
def processed_readings() -> list[dict]:
    """Provide sample processed sensor readings for quality report tests.

    The sample contains normal readings, missing values, corrupted
    measurements, successful and unsuccessful imputations, and
    unusual operating condition classifications.

    Returns:
        A list of processed sensor readings with quality flags.
    """
    return [
        {
            "machine_id": "M001",
            "timestamp": datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
            "temperature": 75.0,
            "vibration": 2.5,
            "pressure": 3.2,
            "rpm": 1500.0,
            "power": 45.0,
            "unusual_operating_condition": False,
            "quality_flags": [],
        },
        {
            "machine_id": "M001",
            "timestamp": datetime(2026, 1, 1, 10, 1, tzinfo=UTC),
            "temperature": 76.5,
            "vibration": 2.5,
            "pressure": 3.2,
            "rpm": 1500.0,
            "power": 45.0,
            "unusual_operating_condition": False,
            "quality_flags": [
                {
                    "sensor": "temperature",
                    "issue": "missing_value",
                    "action": "imputed",
                    "original_value": None,
                }
            ],
        },
        {
            "machine_id": "M001",
            "timestamp": datetime(2026, 1, 1, 10, 2, tzinfo=UTC),
            "temperature": 78.0,
            "vibration": 2.4,
            "pressure": 3.3,
            "rpm": 1550.0,
            "power": 46.0,
            "unusual_operating_condition": True,
            "quality_flags": [
                {
                    "sensor": "vibration",
                    "issue": "sensor_spike",
                    "action": "imputed",
                    "original_value": 250.0,
                },
                {
                    "sensor": "pressure",
                    "issue": "sensor_frozen",
                    "action": "imputed",
                    "original_value": 5.0,
                },
            ],
        },
        {
            "machine_id": "M001",
            "timestamp": datetime(2026, 1, 1, 10, 3, tzinfo=UTC),
            "temperature": 77.0,
            "vibration": 2.5,
            "pressure": 3.2,
            "rpm": None,
            "power": 45.0,
            "unusual_operating_condition": None,
            "quality_flags": [
                {
                    "sensor": "rpm",
                    "issue": "missing_value",
                    "action": "not_imputed",
                    "original_value": None,
                }
            ],
        },
    ]


def test_aggregate_quality_metrics(processed_readings):
    """Verify the calculation of aggregated data quality metrics.

    The test checks whether missing values, corrupted measurements,
    imputation results and unusual operating conditions are counted
    correctly from the supplied processed readings.

    Args:
        processed_readings: Sample processed sensor readings
            provided by the pytest fixture.
    """
    summary = aggregate_quality_metrics(processed_readings)

    assert summary.total_processed_records == 4

    assert summary.missing_values == 2
    assert summary.frozen_values == 1
    assert summary.spike_values == 1
    assert summary.corrupted_measurements == 2

    assert summary.imputed_measurements == 3
    assert summary.unresolved_missing_values == 1

    assert summary.unusual_operating_conditions == 1
    assert summary.unevaluated_records == 1


def test_extract_quality_issues(processed_readings):
    """Verify the extraction of individual sensor quality issues.

    The test checks whether the affected sensor, timestamp,
    detected issue, original value, processed value and
    action are correctly extracted from processed readings.

    Args:
        processed_readings: Sample processed sensor readings
            provided by the pytest fixture.
    """
    issues = extract_quality_issues(processed_readings)

    assert len(issues) == 4

    # Verify the missing temperature value.
    assert issues[0].timestamp == processed_readings[1]["timestamp"]
    assert issues[0].sensor == "temperature"
    assert issues[0].issue == "missing_value"
    assert issues[0].action == "imputed"
    assert issues[0].original_value is None
    assert issues[0].processed_value == 76.5

    # Verify the vibration spike.
    assert issues[1].timestamp == processed_readings[2]["timestamp"]
    assert issues[1].sensor == "vibration"
    assert issues[1].issue == "sensor_spike"
    assert issues[1].action == "imputed"
    assert issues[1].original_value == 250.0
    assert issues[1].processed_value == 2.4

    # Verify the frozen pressure measurement.
    assert issues[2].timestamp == processed_readings[2]["timestamp"]
    assert issues[2].sensor == "pressure"
    assert issues[2].issue == "sensor_frozen"
    assert issues[2].action == "imputed"
    assert issues[2].original_value == 5.0
    assert issues[2].processed_value == 3.3

    # Verify the unresolved missing RPM value.
    assert issues[3].timestamp == processed_readings[3]["timestamp"]
    assert issues[3].sensor == "rpm"
    assert issues[3].issue == "missing_value"
    assert issues[3].action == "not_imputed"
    assert issues[3].original_value is None
    assert issues[3].processed_value is None


def test_generate_quality_report(processed_readings):
    """Verify the generation of a complete quality report.

    The test checks whether machine information, the selected
    time period, model version, aggregated quality metrics
    and detailed quality issues are correctly combined.

    Args:
        processed_readings: Sample processed sensor readings
            provided by the pytest fixture.
    """
    start_time = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)

    end_time = datetime(2026, 1, 1, 11, 0, tzinfo=UTC)

    report = generate_quality_report(
        readings=processed_readings,
        machine_id="M001",
        start_time=start_time,
        end_time=end_time,
        model_version="v1",
        include_details=True,
    )

    # Verify report metadata.
    assert report.machine_id == "M001"
    assert report.start_time == start_time
    assert report.end_time == end_time
    assert report.model_version == "v1"

    # Verify aggregated quality metrics.
    assert report.summary == aggregate_quality_metrics(processed_readings)

    # Verify detailed quality issues.
    # Verify detailed quality issues.
    assert report.quality_issues is not None

    assert report.quality_issues == extract_quality_issues(processed_readings)

    assert len(report.quality_issues) == 4


def test_generate_quality_report_without_details(processed_readings):
    """Verify report generation without detailed quality issues.

    The test checks whether aggregated quality metrics are
    included while individual quality issues are excluded
    when include_details is set to False.

    Args:
        processed_readings: Sample processed sensor readings
            provided by the pytest fixture.
    """
    report = generate_quality_report(
        readings=processed_readings,
        machine_id="M001",
        start_time=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc),
        model_version="v1",
        include_details=False,
    )

    assert report.summary.total_processed_records == 4
    assert report.summary.missing_values == 2
    assert report.summary.corrupted_measurements == 2

    assert report.quality_issues is None
