"""Tests for the generated C2 request models and their hand-written base rules.

Covers CONT2-03: strict, closed, frozen models and the cross-field rules.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from validation_service_c1.c2_client.models import (
    DataAccepted,
    DataDrift,
    ErrorResponse,
    MachineDataRequest,
    QualityFlag,
    Reading,
)

FIRST_TIMESTAMP = "2014-01-14T10:00:00Z"


def flag(**overrides: Any) -> dict[str, Any]:
    """Build a valid imputed temperature flag, with ``overrides`` applied."""
    return {
        "sensor": "temperature",
        "issue": "missing_value",
        "action": "imputed",
        "original_value": None,
        **overrides,
    }


def reading(**overrides: Any) -> dict[str, Any]:
    """Build a valid clean reading, with ``overrides`` applied."""
    return {
        "timestamp": FIRST_TIMESTAMP,
        "operating_mode": "NORMAL",
        "temperature": 55.8,
        "vibration": 4.71,
        "pressure": 96.4,
        "rpm": 1652.3,
        "power": 224.1,
        "unusual_operating_condition": False,
        "quality_flags": [],
        **overrides,
    }


def drift(**overrides: Any) -> dict[str, Any]:
    """Build a valid "nothing detected" data_drift, with ``overrides`` applied."""
    return {"detected": False, "sensors": [], "since": None, **overrides}


def request(**overrides: Any) -> dict[str, Any]:
    """Build a valid one-reading request, with ``overrides`` applied."""
    return {
        "schema_version": "1.0",
        "chunk_id": f"M001-{FIRST_TIMESTAMP}",
        "machine_id": "M001",
        "model_version": "c1-unusual-condition",
        "data_drift": drift(),
        "readings": [reading()],
        **overrides,
    }


def null_temperature(**overrides: Any) -> dict[str, Any]:
    """Build a reading whose temperature is null and flagged left_missing."""
    return reading(
        temperature=None,
        unusual_operating_condition=None,
        quality_flags=[flag(action="left_missing")],
        **overrides,
    )


# Reading


def test_clean_reading_validates_and_int_is_accepted_for_a_float():
    """Five numbers, no flags and unusual_operating_condition false are valid."""
    model = Reading.model_validate(reading(rpm=1500))

    assert model.rpm == 1500.0
    assert model.quality_flags == []


def test_null_value_with_left_missing_flag_validates():
    """A machine-level null carries its left_missing flag and a null verdict."""
    model = Reading.model_validate(null_temperature())

    assert model.temperature is None
    assert model.unusual_operating_condition is None


def test_imputed_value_with_imputed_flag_validates():
    """An imputed value is a number plus an imputed flag."""
    model = Reading.model_validate(
        reading(unusual_operating_condition=None, quality_flags=[flag()])
    )

    assert model.quality_flags[0].action == "imputed"


def test_null_value_without_any_flag_is_rejected():
    """A null temperature needs a flag; the error names the sensor."""
    with pytest.raises(ValidationError, match="temperature"):
        Reading.model_validate(reading(temperature=None))


def test_null_value_with_only_an_imputed_flag_is_rejected():
    """An imputed flag never explains a null value."""
    with pytest.raises(ValidationError, match="temperature"):
        Reading.model_validate(
            reading(
                temperature=None,
                unusual_operating_condition=None,
                quality_flags=[flag()],
            )
        )


def test_null_value_with_left_missing_flag_for_another_sensor_is_rejected():
    """The left_missing flag has to name the null sensor itself."""
    with pytest.raises(ValidationError, match="temperature"):
        Reading.model_validate(
            reading(
                temperature=None,
                unusual_operating_condition=None,
                quality_flags=[flag(sensor="rpm", action="left_missing")],
            )
        )


def test_present_value_with_left_missing_flag_is_rejected():
    """left_missing on a sensor that has a value contradicts the value."""
    with pytest.raises(ValidationError, match="rpm"):
        Reading.model_validate(
            reading(
                unusual_operating_condition=None,
                quality_flags=[flag(sensor="rpm", action="left_missing")],
            )
        )


def test_null_value_with_imputed_flag_for_the_same_sensor_is_rejected():
    """imputed never pairs with a null value."""
    with pytest.raises(ValidationError, match="rpm"):
        Reading.model_validate(
            reading(
                rpm=None,
                unusual_operating_condition=None,
                quality_flags=[flag(sensor="rpm")],
            )
        )


def test_two_flags_for_the_same_sensor_and_issue_are_rejected():
    """At most one flag per (sensor, issue), even when the action differs."""
    with pytest.raises(ValidationError, match="temperature"):
        Reading.model_validate(
            reading(
                unusual_operating_condition=None,
                quality_flags=[flag(), flag(action="left_missing")],
            )
        )


def test_unusual_operating_condition_null_without_flags_is_rejected():
    """null is reserved for readings that carry at least one flag."""
    with pytest.raises(ValidationError, match="unusual_operating_condition"):
        Reading.model_validate(reading(unusual_operating_condition=None))


@pytest.mark.parametrize("verdict", [True, False])
def test_unusual_operating_condition_boolean_with_flags_is_rejected(verdict):
    """A flagged reading has no verdict: true and false are both rejected."""
    with pytest.raises(ValidationError, match="unusual_operating_condition"):
        Reading.model_validate(
            reading(unusual_operating_condition=verdict, quality_flags=[flag()])
        )


def test_missing_value_flag_with_an_original_value_is_rejected():
    """original_value is null for every missing_value flag."""
    with pytest.raises(ValidationError, match="original_value"):
        QualityFlag.model_validate(flag(original_value=12.5))


def test_calendar_invalid_timestamp_is_rejected():
    """The pattern lets month 13 through; the model does not."""
    with pytest.raises(ValidationError, match="timestamp"):
        Reading.model_validate(reading(timestamp="2014-13-01T00:00:00Z"))


# DataDrift


def test_drift_with_nothing_detected_validates():
    """detected false, no sensors and no date is the placeholder shape."""
    model = DataDrift.model_validate(drift())

    assert model.since is None


def test_drift_detected_with_sensors_and_since_validates():
    """detected true needs sensors and a start date."""
    model = DataDrift.model_validate(
        drift(detected=True, sensors=["rpm"], since="2013-07-15T00:00:00Z")
    )

    assert model.sensors == ["rpm"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"detected": True, "sensors": ["rpm", "rpm"], "since": "2013-07-15T00:00:00Z"},
        {"detected": False, "sensors": ["rpm"]},
        {"detected": True, "sensors": [], "since": "2013-07-15T00:00:00Z"},
        {"detected": True, "sensors": ["rpm"], "since": None},
        {"detected": True, "sensors": ["rpm"], "since": "2013-13-15T00:00:00Z"},
    ],
    ids=[
        "duplicate-sensors",
        "not-detected-with-sensors",
        "detected-without-sensors",
        "detected-without-since",
        "calendar-invalid-since",
    ],
)
def test_inconsistent_drift_is_rejected(overrides):
    """Each broken data_drift invariant is its own failure."""
    with pytest.raises(ValidationError):
        DataDrift.model_validate(drift(**overrides))


# MachineDataRequest


def test_valid_request_validates():
    """The helper's default request is valid."""
    model = MachineDataRequest.model_validate(request())

    assert model.chunk_id == "M001-2014-01-14T10:00:00Z"


def test_chunk_id_must_match_machine_and_first_reading():
    """chunk_id is machine_id, a hyphen and the first reading's timestamp."""
    with pytest.raises(ValidationError, match="chunk_id"):
        MachineDataRequest.model_validate(request(chunk_id="M001-2014-01-14T11:00:00Z"))


def test_chunk_id_for_another_machine_is_rejected():
    """A chunk_id naming a different machine is rejected."""
    with pytest.raises(ValidationError, match="chunk_id"):
        MachineDataRequest.model_validate(request(chunk_id=f"M002-{FIRST_TIMESTAMP}"))


def test_readings_out_of_order_are_rejected():
    """Readings must ascend by time."""
    readings = [reading(timestamp="2014-01-14T11:00:00Z"), reading()]

    with pytest.raises(ValidationError, match="ascending"):
        MachineDataRequest.model_validate(
            request(chunk_id="M001-2014-01-14T11:00:00Z", readings=readings)
        )


def test_readings_with_a_repeated_timestamp_are_rejected():
    """Strictly ascending: the same instant twice is rejected."""
    with pytest.raises(ValidationError, match="ascending"):
        MachineDataRequest.model_validate(request(readings=[reading(), reading()]))


def test_sub_second_readings_are_ordered_by_instant_not_by_string():
    """'...10:00:00.5Z' sorts before '...10:00:00Z' as a string but not in time."""
    readings = [reading(timestamp="2014-01-14T10:00:00.5Z"), reading()]

    with pytest.raises(ValidationError, match="ascending"):
        MachineDataRequest.model_validate(
            request(chunk_id="M001-2014-01-14T10:00:00.5Z", readings=readings)
        )


def test_sub_second_readings_in_time_order_validate():
    """The same two instants in time order are valid."""
    readings = [reading(), reading(timestamp="2014-01-14T10:00:00.5Z")]

    assert (
        len(MachineDataRequest.model_validate(request(readings=readings)).readings) == 2
    )


# Strictness


@pytest.mark.parametrize("value", ["55.8", float("nan"), float("inf"), float("-inf")])
def test_reading_rejects_string_and_non_finite_numbers(value):
    """Strict mode and allow_inf_nan=False reject these values."""
    with pytest.raises(ValidationError):
        Reading.model_validate(reading(temperature=value))


def test_unknown_fields_are_rejected():
    """The models are closed."""
    with pytest.raises(ValidationError, match="surprise"):
        Reading.model_validate(reading(surprise=1))


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (QualityFlag, flag(issue="Missing_Value")),
        (QualityFlag, flag(action="Imputed")),
        (QualityFlag, flag(sensor="Temperature")),
        (Reading, reading(operating_mode="normal")),
    ],
    ids=["issue", "action", "sensor", "operating_mode"],
)
def test_wrongly_cased_enum_values_are_rejected(model, payload):
    """Vocabularies are exact: no case folding."""
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_built_models_cannot_be_changed():
    """Frozen models keep chunk_id from going stale in a queue."""
    model = MachineDataRequest.model_validate(request())

    with pytest.raises(ValidationError):
        model.chunk_id = "M001-2014-01-14T11:00:00Z"  # ty: ignore[invalid-assignment]


# Shallow freezing and the safe wire path (WR-01)


def flagged_request() -> MachineDataRequest:
    """Build a request with a flagged reading and a detected drift."""
    return MachineDataRequest.model_validate(
        request(
            data_drift=drift(
                detected=True,
                sensors=["rpm", "temperature"],
                since="2013-07-15T00:00:00Z",
            ),
            readings=[
                reading(),
                reading(
                    timestamp="2014-01-14T11:00:00.5Z",
                    unusual_operating_condition=None,
                    quality_flags=[flag()],
                ),
            ],
        )
    )


@pytest.mark.parametrize(
    "model", [request(), flagged_request().model_dump()], ids=["clean", "flagged"]
)
def test_wire_json_of_a_valid_request_equals_model_dump_json(model):
    """For an unchanged request the safe path adds no byte of difference."""
    built = MachineDataRequest.model_validate(model)

    assert built.to_wire_json() == built.model_dump_json()


def test_lists_inside_a_frozen_request_can_still_be_changed():
    """Documents the shallow freeze: assignment is blocked, list changes are not."""
    built = MachineDataRequest.model_validate(request())

    built.readings.insert(
        0, Reading.model_validate(reading(timestamp="2014-01-14T09:00:00Z"))
    )

    assert len(built.readings) == 2
    assert built.model_dump_json()  # the unsafe path serialises it anyway


def test_wire_json_rejects_a_reading_inserted_after_build():
    """A new first reading makes chunk_id stale; the safe path catches it."""
    built = MachineDataRequest.model_validate(request())
    earlier = Reading.model_validate(reading(timestamp="2014-01-14T09:00:00Z"))

    built.readings.insert(0, earlier)

    with pytest.raises(ValidationError, match="chunk_id"):
        built.to_wire_json()


def test_wire_json_rejects_a_flag_appended_after_build():
    """A flag on a reading that claims a verdict breaks the reading rules."""
    built = MachineDataRequest.model_validate(request())

    built.readings[0].quality_flags.append(QualityFlag.model_validate(flag()))

    with pytest.raises(ValidationError, match="unusual_operating_condition"):
        built.to_wire_json()


def test_wire_json_rejects_a_drift_sensor_appended_after_build():
    """detected false with a sensor listed breaks the data_drift rules."""
    built = MachineDataRequest.model_validate(request())

    built.data_drift.sensors.append("rpm")

    with pytest.raises(ValidationError, match="data_drift"):
        built.to_wire_json()


# Responses stay lenient


def test_responses_accept_extra_fields_and_a_list_detail():
    """C2 may add response fields or send a list as detail."""
    accepted = DataAccepted.model_validate({"status": "ok", "new_field": 1})
    error = ErrorResponse.model_validate({"error": "bad", "detail": [{"loc": ["x"]}]})

    assert accepted.status == "ok"
    assert error.detail == [{"loc": ["x"]}]
