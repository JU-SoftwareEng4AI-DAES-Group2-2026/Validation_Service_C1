import os
import time
import typing
from datetime import datetime

import pytest
from pydantic import ValidationError

from validation_service_c1.schema import (
    MACHINE_ID_PATTERN,
    OperatingMode,
    SensorBatch,
    SensorRecord,
)


@pytest.fixture
def valid_record():
    """Provide a fresh, valid dictionary for each test."""
    return {
        "timestamp": "2012-01-14T00:00:00",
        "machine_id": "M001",
        "operating_mode": "HIGH_LOAD",
        "temperature": 46.5,
        "vibration": 1.6,
        "pressure": 98.8,
        "rpm": 2188.4,
        "power": 316.2,
    }


# ---------------------------------------------------------------------------
# Valid input
# ---------------------------------------------------------------------------
def test_valid_record_is_accepted(valid_record):
    """A complete record should validate and parse its timestamp."""
    record = SensorRecord.model_validate(valid_record)

    assert record.machine_id == "M001"
    assert record.temperature == 46.5
    assert record.timestamp == datetime(2012, 1, 14, 0, 0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" high_load ", "HIGH_LOAD"),
        ("high load", "HIGH_LOAD"),
        ("High-Load", "HIGH_LOAD"),
        ("normal load", "NORMAL"),
        ("normal", "NORMAL"),
        ("idle", "IDLE"),
        ("OVERLOAD", "OVERLOAD"),
    ],
)
def test_operating_mode_is_normalised(valid_record, raw, expected):
    valid_record["operating_mode"] = raw

    record = SensorRecord.model_validate(valid_record)

    assert record.operating_mode == expected


@pytest.mark.parametrize(
    "sensor", ["temperature", "vibration", "pressure", "rpm", "power"]
)
def test_missing_sensor_value_is_accepted(valid_record, sensor):
    """Missing measurements must be available for later imputation."""
    valid_record[sensor] = None

    record = SensorRecord.model_validate(valid_record)

    assert getattr(record, sensor) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("temperature", 1052.5),  # sensor spike
        ("vibration", -0.12),  # negative, exists in the real data
    ],
)
def test_out_of_range_values_are_accepted(valid_record, field, value):
    """Only types are validated; suspicious values must reach the ML model."""
    valid_record[field] = value

    record = SensorRecord.model_validate(valid_record)

    assert getattr(record, field) == value


# ---------------------------------------------------------------------------
# Invalid input
# ---------------------------------------------------------------------------
def test_omitted_required_field_is_rejected(valid_record):
    """A nullable value is allowed, but its field must still be present."""
    del valid_record["temperature"]

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == ("temperature",)
    assert exc.value.errors()[0]["type"] == "missing"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timestamp", "not-a-date"),
        ("machine_id", int),
        ("operating_mode", "UNKNOWN"),
        ("operating_mode", 5),
        ("temperature", "hot"),
        ("temperature", float("nan")),
        ("temperature", float("inf")),
        ("temperature", float("-inf")),
    ],
)
def test_invalid_field_is_rejected(valid_record, field, value):
    """Reject wrong types / unknown categories and name the field responsible."""
    valid_record[field] = value

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == (field,)


def test_unexpected_record_field_is_rejected(valid_record):
    """Unexpected fields should not be silently ignored."""
    valid_record["temprature"] = 46.5

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == ("temprature",)
    assert exc.value.errors()[0]["type"] == "extra_forbidden"


def test_missing_machine_id_is_rejected(valid_record):
    """Every record must say which machine it came from."""
    del valid_record["machine_id"]

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == ("machine_id",)
    assert exc.value.errors()[0]["type"] == "missing"


def test_null_machine_id_is_rejected(valid_record):
    """null is not a machine id either (only sensor readings may be null)."""
    valid_record["machine_id"] = None

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == ("machine_id",)


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------
def test_batch_accepts_multiple_machines(valid_record):
    """A batch may contain records from different machines."""
    second_record = valid_record.copy()
    second_record["machine_id"] = "M002"

    batch = SensorBatch.model_validate({"records": [valid_record, second_record]})

    assert [record.machine_id for record in batch.records] == ["M001", "M002"]


def test_empty_batch_is_rejected():
    """A request must contain at least one record."""
    with pytest.raises(ValidationError) as exc:
        SensorBatch.model_validate({"records": []})

    assert exc.value.errors()[0]["loc"] == ("records",)


def test_batch_rejects_an_invalid_record(valid_record):
    """Validation must check every record, including later items."""
    invalid_record = valid_record.copy()
    invalid_record["temperature"] = "hot"

    with pytest.raises(ValidationError) as exc:
        SensorBatch.model_validate({"records": [valid_record, invalid_record]})

    # Index 1 identifies the second record in the batch.
    assert exc.value.errors()[0]["loc"] == ("records", 1, "temperature")


def test_missing_records_field_is_rejected():
    """The request must include the "records" key."""
    with pytest.raises(ValidationError) as exc:
        SensorBatch.model_validate({})

    assert exc.value.errors()[0]["loc"] == ("records",)
    assert exc.value.errors()[0]["type"] == "missing"


def test_unexpected_batch_field_is_rejected(valid_record):
    """Only "records" is allowed at the top level of the request."""
    with pytest.raises(ValidationError) as exc:
        SensorBatch.model_validate({"records": [valid_record], "unexpected": "value"})

    assert exc.value.errors()[0]["loc"] == ("unexpected",)
    assert exc.value.errors()[0]["type"] == "extra_forbidden"


# ---------------------------------------------------------------------------
# Machine id range (REF-02, D-12)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("machine_id", ["M001", "M010", "M019", "M020"])
def test_machine_id_in_range_is_accepted(valid_record, machine_id):
    """Ids M001 to M020 validate."""
    valid_record["machine_id"] = machine_id

    assert SensorRecord.model_validate(valid_record).machine_id == machine_id


@pytest.mark.parametrize(
    "machine_id",
    [
        "M000",
        "M021",
        "M999",
        "m001",
        " M001",
        "M001 ",
        "M001\n",
        "M1",
        "M0001",
        "",
    ],
    ids=[
        "zero",
        "above_range",
        "m999",
        "lowercase",
        "leading_space",
        "trailing_space",
        "trailing_newline",
        "short",
        "long",
        "empty",
    ],
)
def test_machine_id_out_of_range_is_rejected(valid_record, machine_id):
    """Near-miss and out-of-range ids are rejected with a pattern mismatch."""
    valid_record["machine_id"] = machine_id

    with pytest.raises(ValidationError) as excinfo:
        SensorRecord.model_validate(valid_record)

    assert excinfo.value.errors()[0]["type"] == "string_pattern_mismatch"
    assert excinfo.value.errors()[0]["loc"] == ("machine_id",)


def test_shared_definitions_are_exposed():
    """OperatingMode and MACHINE_ID_PATTERN are defined once and used by the model."""
    assert typing.get_args(OperatingMode) == (
        "HIGH_LOAD",
        "NORMAL",
        "IDLE",
        "OVERLOAD",
    )
    assert SensorRecord.model_fields["operating_mode"].annotation is OperatingMode
    assert MACHINE_ID_PATTERN == r"^M0(0[1-9]|1[0-9]|20)$"


# ---------------------------------------------------------------------------
# UTC normalisation (D-11, CONT-04)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw",
    ["2014-01-14T12:00:00+02:00", "2014-01-14T10:00:00Z", "2014-01-14T10:00:00"],
    ids=["plus02", "z", "naive"],
)
def test_timestamp_is_naive_utc(valid_record, raw):
    """Aware input becomes naive UTC; naive input is unchanged."""
    valid_record["timestamp"] = raw

    record = SensorRecord.model_validate(valid_record)

    assert record.timestamp == datetime(2014, 1, 14, 10, 0)
    assert record.timestamp.tzinfo is None


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is unavailable")
def test_naive_timestamp_ignores_host_timezone(valid_record):
    """A naive timestamp is not shifted by the host's TZ setting."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        valid_record["timestamp"] = "2014-01-14T10:00:00"
        record = SensorRecord.model_validate(valid_record)
    finally:
        if previous is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = previous
        time.tzset()

    assert record.timestamp == datetime(2014, 1, 14, 10, 0)


# ---------------------------------------------------------------------------
# In-chunk duplicates (D-10)
# ---------------------------------------------------------------------------
def test_duplicate_machine_instant_is_rejected_across_spellings(valid_record):
    """One machine at one UTC instant twice is rejected, whatever the spelling."""
    first = {**valid_record, "timestamp": "2014-01-14T10:00:00"}
    second = {**valid_record, "timestamp": "2014-01-14T12:00:00+02:00"}

    with pytest.raises(ValidationError) as excinfo:
        SensorBatch.model_validate({"records": [first, second]})

    error = excinfo.value.errors()[0]
    assert error["type"] == "duplicate_reading"
    assert "records 0 and 1" in error["msg"]


def test_same_instant_on_two_machines_is_accepted(valid_record):
    """Different machines may share a timestamp."""
    first = {**valid_record, "machine_id": "M001"}
    second = {**valid_record, "machine_id": "M002"}

    batch = SensorBatch.model_validate({"records": [first, second]})

    assert len(batch.records) == 2


@pytest.mark.parametrize(
    "raw",
    ["0001-01-01T00:00:00+02:00", "9999-12-31T23:59:59-02:00"],
    ids=["min_boundary", "max_boundary"],
)
def test_timestamp_outside_utc_range_is_a_validation_error(valid_record, raw):
    """An aware timestamp whose UTC instant overflows is a ValidationError."""
    valid_record["timestamp"] = raw

    with pytest.raises(ValidationError) as exc:
        SensorRecord.model_validate(valid_record)

    assert exc.value.errors()[0]["loc"] == ("timestamp",)
