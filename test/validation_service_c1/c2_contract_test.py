"""Tests for the strict C2 request model and its JSON Schema (CONT-01, CONT-08).

Accept/reject cases follow test_schemas.py. Builder behaviour on frames lives in
c2_builder_test.py. Every test builds its own input, so none share mutable state.
"""

import json
from typing import get_args

import pytest
from pydantic import ValidationError

from validation_service_c1 import c2_contract, detect_and_impute, schema
from validation_service_c1.c2_contract import (
    UTC_TIMESTAMP_PATTERN,
    C2Request,
    FlagName,
    SensorReading,
    render_schema,
)
from validation_service_c1.detect_and_impute import SENSOR_DATA, SensorName
from validation_service_c1.schema import MACHINE_ID_PATTERN


def reading(**overrides):
    """A valid reading with every sensor present and no flags."""
    base = {
        "timestamp": "2014-01-14T10:00:00Z",
        "operating_mode": "NORMAL",
        "temperature": 70.0,
        "vibration": 0.3,
        "pressure": 5.0,
        "rpm": 1500.0,
        "power": 12.0,
        "flags": {},
    }
    base.update(overrides)
    return base


def request(readings=None, **overrides):
    """A valid request body for machine M001."""
    body = {
        "machine_id": "M001",
        "sensor_readings": [reading()] if readings is None else readings,
    }
    body.update(overrides)
    return body


# --------------------------------------------------------------------------
# Accepted input


def test_valid_reading_with_all_sensors_and_empty_flags_validates():
    """CONT-01: the plain happy path; empty flags are accepted."""
    model = C2Request.model_validate(request())

    assert model.sensor_readings[0].flags == {}


def test_int_value_validates_for_a_float_field():
    """D-01: strict floats still accept integers, so rpm 1500 is fine."""
    model = C2Request.model_validate(request([reading(rpm=1500)]))

    assert model.sensor_readings[0].rpm == 1500.0


@pytest.mark.parametrize(
    "stamp", ["2014-01-14T10:00:00Z", "2014-01-14T10:00:00.123456Z"]
)
def test_utc_z_timestamps_are_accepted(stamp):
    """CONT-04: Z timestamps with and without microseconds validate."""
    C2Request.model_validate(request([reading(timestamp=stamp)]))


def test_null_with_missing_value_flag_validates():
    """D-02: a null sensor is fine when its flags carry missing_value."""
    body = request(
        [reading(temperature=None, flags={"temperature": ["missing_value"]})]
    )

    assert C2Request.model_validate(body).sensor_readings[0].temperature is None


# --------------------------------------------------------------------------
# Rejected input


def test_chunk_id_in_the_body_is_rejected():
    """CONT-03: chunk_id travels in a header, never in the body."""
    with pytest.raises(ValidationError, match="chunk_id"):
        C2Request.model_validate(request(chunk_id="M001-x"))


def test_extra_reading_field_is_rejected():
    """CONT-05, M6: label columns cannot ride along in a reading."""
    with pytest.raises(ValidationError, match="anomaly"):
        C2Request.model_validate(request([reading(anomaly=1)]))


@pytest.mark.parametrize(
    "value",
    [float("inf"), float("nan"), "1500"],
    ids=["inf", "nan", "string"],
)
def test_non_finite_and_string_numbers_are_rejected(value):
    """T-01-08: allow_inf_nan=False and strict reject these sensor values."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request([reading(rpm=value)]))


@pytest.mark.parametrize(
    "flags",
    [
        {"rpm": ["Missing_Value"]},
        {"rpm": ["spike"]},
        {"TEMPERATURE": ["missing_value"]},
        {"humidity": ["missing_value"]},
        {" rpm": ["missing_value"]},
        {"rpm": [" missing_value"]},
        {"rpm": []},
        {"rpm": ["missing_value", "missing_value"]},
    ],
    ids=[
        "flag-case",
        "flag-unknown",
        "sensor-case",
        "sensor-unknown",
        "sensor-space",
        "flag-space",
        "empty-list",
        "duplicate-flag",
    ],
)
def test_bad_flag_names_keys_and_lists_are_rejected(flags):
    """CONT-08: names match exactly, lists are non-empty and duplicate-free."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request([reading(flags=flags)]))


def test_null_without_missing_value_is_rejected_naming_sensor_and_flag():
    """D-02: a null sensor must say why."""
    with pytest.raises(ValidationError) as caught:
        C2Request.model_validate(request([reading(temperature=None)]))

    message = str(caught.value)
    assert "temperature" in message
    assert "missing_value" in message


def test_null_with_only_another_flag_is_rejected():
    """D-02: value_spike does not explain a null."""
    body = request([reading(temperature=None, flags={"temperature": ["value_spike"]})])

    with pytest.raises(ValidationError, match="missing_value"):
        C2Request.model_validate(body)


@pytest.mark.parametrize(
    "stamp",
    [
        "2014-01-14T10:00:00",
        "2014-01-14T12:00:00+02:00",
        "2014-13-01T00:00:00Z",
        "2014-02-30T00:00:00Z",
        "2014-01-14T25:00:00Z",
    ],
    ids=["no-z", "offset", "month-13", "feb-30", "hour-25"],
)
def test_non_z_or_calendar_invalid_timestamps_are_rejected(stamp):
    """CONT-04: only real UTC instants spelled with Z pass."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request([reading(timestamp=stamp)]))


@pytest.mark.parametrize("machine_id", ["M021", "m001", "M001 ", "M000", ""])
def test_machine_ids_outside_m001_to_m020_are_rejected(machine_id):
    """CONT-01: the machine id pattern is the ingest pattern."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request(machine_id=machine_id))


def test_empty_sensor_readings_are_rejected():
    """CONT-01: a request without readings is meaningless."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request([]))


def test_unknown_operating_mode_is_rejected():
    """CONT-01: only the shared operating modes are accepted."""
    with pytest.raises(ValidationError):
        C2Request.model_validate(request([reading(operating_mode="BANANA")]))


# --------------------------------------------------------------------------
# One vocabulary


def test_sensor_vocabulary_has_one_definition():
    """CONT-08: the C2 model reuses the imputation vocabulary."""
    assert c2_contract.SensorName is detect_and_impute.SensorName
    assert get_args(SensorName) == tuple(SENSOR_DATA)


def test_flag_vocabulary_is_exactly_the_three_agreed_flags():
    """CONT-08: the flag enum matches C2's draft."""
    assert get_args(FlagName) == ("missing_value", "value_spike", "sensor_drift")


def test_operating_mode_comes_from_the_ingest_schema():
    """D-04: SensorReading reuses schema.OperatingMode."""
    annotation = SensorReading.model_fields["operating_mode"].annotation

    assert annotation is schema.OperatingMode


# --------------------------------------------------------------------------
# JSON Schema


def test_rendered_schema_is_2020_12_and_ends_with_a_newline():
    """D-14: the document declares its dialect and satisfies end-of-file-fixer."""
    text = render_schema()

    assert text.endswith("\n")
    assert json.loads(text)["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_rendered_schema_forbids_additional_properties():
    """CONT-01: unknown fields are rejected by the schema too."""
    doc = json.loads(render_schema())

    assert doc["additionalProperties"] is False
    assert doc["$defs"]["SensorReading"]["additionalProperties"] is False


def test_rendered_schema_carries_the_patterns():
    """CONT-04: machine id and timestamp patterns appear verbatim."""
    doc = json.loads(render_schema())

    assert doc["properties"]["machine_id"]["pattern"] == MACHINE_ID_PATTERN
    stamp = doc["$defs"]["SensorReading"]["properties"]["timestamp"]
    assert stamp["pattern"] == UTC_TIMESTAMP_PATTERN


def test_rendered_schema_limits_flag_keys_to_the_five_sensors():
    """CONT-08: flags propertyNames enumerate the sensors in order."""
    flags = json.loads(render_schema())["$defs"]["SensorReading"]["properties"]["flags"]

    assert flags["propertyNames"]["enum"] == SENSOR_DATA


def test_rendered_schema_flag_lists_are_non_empty_and_unique():
    """CONT-08: minItems 1 and uniqueItems true on flag lists."""
    flags = json.loads(render_schema())["$defs"]["SensorReading"]["properties"]["flags"]
    items = flags["additionalProperties"]

    assert items["minItems"] == 1
    assert items["uniqueItems"] is True


def test_rendered_schema_states_null_requires_missing_value_per_sensor():
    """D-02, D-03: one if/then clause per sensor, in sensor order."""
    clauses = json.loads(render_schema())["$defs"]["SensorReading"]["allOf"]

    assert len(clauses) == len(SENSOR_DATA)
    for sensor, clause in zip(SENSOR_DATA, clauses, strict=True):
        assert clause["if"] == {
            "properties": {sensor: {"type": "null"}},
            "required": [sensor],
        }
        assert clause["then"]["properties"]["flags"] == {
            "properties": {sensor: {"contains": {"const": "missing_value"}}},
            "required": [sensor],
        }
