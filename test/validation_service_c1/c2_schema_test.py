"""Tests for the C2 drift-chunk models and build_c2_requests (c2_schema.py).

The builder is fed real pipeline output (detect_and_impute or
detect_remove_and_impute), so these tests also pin the contract between the
quality_flags column and the QualityFlag model.
"""

import json
import logging
from datetime import UTC, datetime, timedelta, timezone

import polars as pl
import pytest
from pydantic import ValidationError

from validation_service_c1.c2_schema import (
    PLACEHOLDER_UNUSUAL_CONDITION,
    DataDrift,
    DriftChunk,
    QualityFlag,
    Reading,
    build_c2_requests,
)
from validation_service_c1.chunk_service import CHUNK_SCHEMA
from validation_service_c1.corrupted_measurements import detect_remove_and_impute
from validation_service_c1.detect_and_impute import detect_and_impute


def make_row(hour=0, machine_id="M006", mode="NORMAL", **overrides):
    """One raw reading. Values change every hour so no sensor looks frozen."""
    row = {
        "timestamp": datetime(2013, 9, 2, 14) + timedelta(hours=hour),
        "machine_id": machine_id,
        "operating_mode": mode,
        "temperature": 55.0 + hour,
        "vibration": 0.30 + hour / 100,
        "pressure": 96.0 + hour,
        "rpm": 1650.0 + hour,
        "power": 224.0 + hour,
    }
    row.update(overrides)
    return row


def imputed_frame(rows, pipeline=detect_and_impute):
    """Run the given pipeline on raw rows, as chunk_service does."""
    return pipeline(pl.DataFrame(rows, schema=CHUNK_SCHEMA))


def make_reading(hour=0, **overrides):
    """One valid Reading for model-level tests."""
    fields = {
        "timestamp": datetime(2013, 9, 2, 14 + hour, tzinfo=UTC),
        "operating_mode": "NORMAL",
        "temperature": 55.8,
        "vibration": 4.71,
        "pressure": 96.4,
        "rpm": 1652.3,
        "power": 224.1,
        "unusual_operating_condition": False,
    }
    fields.update(overrides)
    return Reading.model_validate(fields)


# --------------------------------------------------------------------------
# build_c2_requests: shape of the output
# --------------------------------------------------------------------------
def test_one_chunk_per_machine_ordered_by_machine_id():
    rows = [make_row(0, "M007"), make_row(0, "M002"), make_row(1, "M007")]
    chunks = build_c2_requests(imputed_frame(rows))

    assert [c.machine_id for c in chunks] == ["M002", "M007"]
    assert [len(c.readings) for c in chunks] == [1, 2]
    assert all(isinstance(c, DriftChunk) for c in chunks)


def test_readings_are_sorted_and_chunk_id_uses_the_first_timestamp():
    rows = [make_row(2), make_row(0), make_row(1)]
    (chunk,) = build_c2_requests(imputed_frame(rows))

    timestamps = [r.timestamp for r in chunk.readings]
    assert timestamps == sorted(timestamps)
    assert chunk.chunk_id == "M006-2013-09-02T14:00:00Z"


def test_constants_and_default_data_drift():
    (chunk,) = build_c2_requests(imputed_frame([make_row(0)]))

    assert chunk.schema_version == "1.0"
    assert chunk.model_version == "c1-unusual-condition"
    assert chunk.data_drift == DataDrift(detected=False, sensors=[], since=None)


def test_wire_json_matches_the_agreed_shape():
    (chunk,) = build_c2_requests(imputed_frame([make_row(0)]))
    wire = json.loads(chunk.model_dump_json())

    assert set(wire) == {"schema_version", "chunk_id", "machine_id", "model_version", "data_drift", "readings"}
    reading = wire["readings"][0]
    assert set(reading) == {
        "timestamp",
        "operating_mode",
        "temperature",
        "vibration",
        "pressure",
        "rpm",
        "power",
        "unusual_operating_condition",
        "quality_flags",
    }
    assert reading["timestamp"] == "2013-09-02T14:00:00Z"
    assert wire["data_drift"] == {"detected": False, "sensors": [], "since": None}


def test_label_and_flag_columns_never_reach_the_payload():
    """Extra columns (training labels, *_imputed) are not copied into a reading (M6)."""
    frame = imputed_frame([make_row(0)]).with_columns(
        anomaly=pl.lit(1), anomaly_type=pl.lit("spike"), concept_drift_active=pl.lit(True)
    )
    (chunk,) = build_c2_requests(frame)
    reading = json.loads(chunk.model_dump_json())["readings"][0]

    assert not {"anomaly", "anomaly_type", "concept_drift_active", "machine_id"} & set(reading)
    assert not any(key.endswith("_imputed") for key in reading)


def test_empty_frame_gives_no_chunks():
    empty = detect_and_impute(pl.DataFrame(schema=CHUNK_SCHEMA))
    assert build_c2_requests(empty) == []


def test_missing_column_is_reported():
    frame = imputed_frame([make_row(0)]).drop("quality_flags")
    with pytest.raises(ValueError, match="quality_flags"):
        build_c2_requests(frame)


def test_input_frame_is_not_modified():
    frame = imputed_frame([make_row(1), make_row(0)])
    before = frame.clone()
    build_c2_requests(frame)
    assert frame.equals(before)


def test_machine_outside_the_fleet_is_rejected():
    tmp = imputed_frame([make_row(0, machine_id="M021")])
    with pytest.raises(ValidationError):
        build_c2_requests(tmp)


# --------------------------------------------------------------------------
# build_c2_requests: quality flags and unusual_operating_condition
# --------------------------------------------------------------------------
def test_imputed_value_is_flagged_and_sent_as_the_median():
    rows = [make_row(0), make_row(1, power=None), make_row(2)]
    (chunk,) = build_c2_requests(imputed_frame(rows))
    flagged = chunk.readings[1]

    assert flagged.power == pytest.approx(225.0)  # median of 224 and 226
    assert flagged.quality_flags == [
        QualityFlag(sensor="power", issue="missing_value", action="imputed", original_value=None)
    ]


def test_clean_reading_gets_placeholder_and_flagged_reading_gets_null():
    rows = [make_row(0), make_row(1, power=None), make_row(2)]
    (chunk,) = build_c2_requests(imputed_frame(rows))

    placeholder = PLACEHOLDER_UNUSUAL_CONDITION
    assert [r.unusual_operating_condition for r in chunk.readings] == [placeholder, None, placeholder]
    assert chunk.readings[0].quality_flags == []


def test_spike_is_flagged_with_the_removed_original_value():
    rows = [make_row(0), make_row(1, temperature=1050.0), make_row(2), make_row(3)]
    (chunk,) = build_c2_requests(imputed_frame(rows, pipeline=detect_remove_and_impute))
    spiked = chunk.readings[1]

    assert spiked.temperature < 100  # the spike was replaced by an imputed value
    assert spiked.quality_flags == [
        QualityFlag(sensor="temperature", issue="sensor_spike", action="imputed", original_value=1050.0)
    ]


def test_unusual_condition_column_is_used_when_present():
    frame = imputed_frame([make_row(0), make_row(1)]).with_columns(unusual_operating_condition=pl.Series([True, False]))
    (chunk,) = build_c2_requests(frame)
    assert [r.unusual_operating_condition for r in chunk.readings] == [True, False]


def test_flagged_reading_is_null_even_if_the_model_judged_it():
    rows = [make_row(0), make_row(1, power=None), make_row(2)]
    frame = imputed_frame(rows).with_columns(unusual_operating_condition=pl.Series([True, True, False]))
    (chunk,) = build_c2_requests(frame)
    assert [r.unusual_operating_condition for r in chunk.readings] == [True, None, False]


def test_data_drift_is_taken_per_machine():
    drift = DataDrift(detected=True, sensors=["rpm"], since=datetime(2013, 7, 15, tzinfo=UTC))
    rows = [make_row(0, "M006"), make_row(0, "M007")]
    m006, m007 = build_c2_requests(imputed_frame(rows), data_drift={"M006": drift})

    assert m006.data_drift == drift
    assert m007.data_drift.detected is False


# --------------------------------------------------------------------------
# build_c2_requests: sensors that could not be filled
# --------------------------------------------------------------------------
def test_reading_with_an_unfillable_sensor_is_skipped_and_logged(caplog):
    """A machine with no rpm at all in the chunk cannot be sent (rpm must be a number)."""
    rows = [make_row(0, "M006", rpm=None), make_row(1, "M006", rpm=None), make_row(0, "M007")]
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        chunks = build_c2_requests(imputed_frame(rows))

    assert [c.machine_id for c in chunks] == ["M007"]
    skipped = [r for r in caplog.records if "skipped reading" in r.getMessage()]
    assert len(skipped) == 2
    assert all("M006" in r.getMessage() and "rpm" in r.getMessage() for r in skipped)


def test_skip_log_contains_no_sensor_values(caplog):
    rows = [make_row(0, rpm=None, temperature=61.234)]
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        build_c2_requests(imputed_frame(rows))

    assert "61.234" not in caplog.text
    assert "224" not in caplog.text  # power value


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
def test_chunk_id_must_match_machine_and_first_timestamp():
    tmp_reading = make_reading(0)
    with pytest.raises(ValidationError, match="chunk_id must be"):
        DriftChunk(
            schema_version="1.0",
            chunk_id="M006-2013-09-02T15:00:00Z",
            machine_id="M006",
            model_version="v1",
            data_drift=DataDrift(detected=False),
            readings=[tmp_reading],
        )


def test_readings_must_be_unique_and_ascending():
    tmp_reading0 = make_reading(0)
    tmp_reading1 = make_reading(1)
    with pytest.raises(ValidationError, match="ascending"):
        DriftChunk(
            schema_version="1.0",
            chunk_id="M006-2013-09-02T15:00:00Z",
            machine_id="M006",
            model_version="v1",
            data_drift=DataDrift(detected=False),
            readings=[tmp_reading1, tmp_reading0],
        )


def test_reading_rejects_non_utc_timestamp():
    cet = timezone(timedelta(hours=1))
    with pytest.raises(ValidationError, match="UTC"):
        make_reading(timestamp=datetime(2013, 9, 2, 14, tzinfo=cet))


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_reading_rejects_non_finite_sensor_values(value):
    with pytest.raises(ValidationError):
        make_reading(temperature=value)


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, 0.5])
def test_reading_rejects_non_bool_unusual_condition(value):
    with pytest.raises(ValidationError):
        make_reading(unusual_operating_condition=value)


def test_unflagged_reading_must_not_have_null_unusual_condition():
    with pytest.raises(ValidationError, match="must be true or false"):
        make_reading(unusual_operating_condition=None)


@pytest.mark.parametrize("value", [True, False])
def test_flagged_reading_must_have_null_unusual_condition(value):
    flag = QualityFlag(sensor="rpm", issue="missing_value", action="imputed", original_value=None)
    with pytest.raises(ValidationError, match="must be null"):
        make_reading(quality_flags=[flag], unusual_operating_condition=value)


def test_unusual_condition_is_required():
    fields = make_reading().model_dump()
    del fields["unusual_operating_condition"]
    with pytest.raises(ValidationError):
        Reading.model_validate(fields)


def test_flagged_reading_serialises_null_unusual_condition():
    flag = QualityFlag(sensor="temperature", issue="missing_value", action="imputed", original_value=None)
    reading = make_reading(quality_flags=[flag], unusual_operating_condition=None)
    wire = json.loads(reading.model_dump_json())
    assert wire["unusual_operating_condition"] is None
    assert wire["quality_flags"] == [
        {"sensor": "temperature", "issue": "missing_value", "action": "imputed", "original_value": None}
    ]


def test_reading_rejects_extra_fields():
    with pytest.raises(ValidationError):
        make_reading(anomaly=1)


def test_reading_rejects_duplicate_flags():
    flag = QualityFlag(sensor="rpm", issue="missing_value", action="imputed", original_value=None)
    with pytest.raises(ValidationError, match="duplicate"):
        make_reading(quality_flags=[flag, flag], unusual_operating_condition=None)


@pytest.mark.parametrize(
    ("issue", "original_value"),
    [("missing_value", 1.0), ("sensor_spike", None), ("sensor_frozen", None)],
)
def test_quality_flag_original_value_rules(issue, original_value):
    with pytest.raises(ValidationError, match="original_value"):
        QualityFlag(sensor="rpm", issue=issue, action="imputed", original_value=original_value)


def test_quality_flag_rejects_not_imputed_action():
    """The pipeline's "not_imputed" is not in the schema; the builder skips those rows."""
    with pytest.raises(ValidationError):
        QualityFlag.model_validate(
            {"sensor": "rpm", "issue": "missing_value", "action": "not_imputed", "original_value": None}
        )


@pytest.mark.parametrize(
    "fields",
    [
        {"detected": True, "sensors": []},
        {"detected": False, "sensors": ["rpm"]},
        {"detected": False, "since": datetime(2013, 7, 15, tzinfo=UTC)},
        {"detected": True, "sensors": ["rpm", "rpm"]},
    ],
)
def test_data_drift_rejects_inconsistent_values(fields):
    with pytest.raises(ValidationError):
        DataDrift(**fields)


def test_data_drift_since_serialises_with_z():
    drift = DataDrift(detected=True, sensors=["rpm"], since=datetime(2013, 7, 15, tzinfo=UTC))
    assert json.loads(drift.model_dump_json())["since"] == "2013-07-15T00:00:00Z"
