"""Hand-written base classes for the generated C2 request models.

datamodel-codegen derives the field types from docs/c2-openapi.yaml; the classes
here hold what a generated type cannot say. The generator makes each generated
class inherit from one of them (``base-class`` and ``base-class-map`` in
pyproject.toml), so the rules run on every construction, including nested ones.

Each rule that the spec also states as an allOf if/then clause names that clause
in its comment; test/validation_service_c1/c2_openapi_spec_test.py checks that
the spec and these validators agree.
"""

from datetime import datetime
from typing import Any, Self, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from ..detect_and_impute import SensorName

MISSING_VALUE = "missing_value"
IMPUTED = "imputed"
LEFT_MISSING = "left_missing"


def _field(model: BaseModel, name: str) -> Any:
    """Read a field that only the generated subclass declares.

    A plain ``self.name`` in a base class would not type-check, because the
    field exists on the generated class, not here.
    """
    return getattr(model, name)


def _parse_utc(value: str) -> datetime:
    """Parse a UTC ``Z`` timestamp, rejecting dates the pattern lets through.

    The spec pattern accepts month 13; this does not. Comparing the parsed
    instants (never the strings) keeps "...10:00:00.5Z" after "...10:00:00Z".

    Raises:
        ValueError: If ``value`` is not a real calendar instant.
    """
    try:
        return datetime.fromisoformat(value[:-1])
    except ValueError as exc:
        raise ValueError(f"{value!r} is not a valid UTC timestamp") from exc


class StrictModel(BaseModel):
    """Config shared by every request model."""

    # strict stops lax coercion such as "1500" -> 1500.0; allow_inf_nan stops
    # NaN being serialised as null (which C2 would read as a missing value);
    # frozen blocks attribute assignment only (chunk_id cannot be reassigned).
    # It is shallow: the readings, quality_flags and data_drift.sensors lists
    # can still be changed in place, and nothing re-runs the validators. That
    # is why RequestBase.to_wire_json re-validates before a body is sent. The
    # generated subclass adds extra="forbid"; Pydantic merges the two configs.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, frozen=True)


class QualityFlagBase(StrictModel):
    """Base of QualityFlag: a missing_value flag never carries a number."""

    @model_validator(mode="after")
    def _missing_value_has_no_original(self) -> Self:
        # Spec: QualityFlag allOf, issue missing_value => original_value null (A4).
        if (
            _field(self, "issue") == MISSING_VALUE
            and _field(self, "original_value") is not None
        ):
            raise ValueError("original_value must be null for a missing_value flag")
        return self


class ReadingBase(StrictModel):
    """Base of Reading: flags agree with the values and the verdict."""

    @model_validator(mode="after")
    def _timestamp_is_a_real_instant(self) -> Self:
        _parse_utc(_field(self, "timestamp"))
        return self

    @model_validator(mode="after")
    def _flags_match_values(self) -> Self:
        flags = _field(self, "quality_flags")

        # Model only (D-07): at most one flag per (sensor, issue), whatever the
        # action. The spec's uniqueItems only catches identical flags.
        seen: set[tuple[str, str]] = set()
        for flag in flags:
            key = (flag.sensor, flag.issue)
            if key in seen:
                raise ValueError(
                    f"more than one {flag.issue} flag for {flag.sensor} in quality_flags"
                )
            seen.add(key)

        # Spec: Reading allOf, one if/then/else clause per sensor (D-06).
        for sensor in get_args(SensorName):
            sensor_flags = [flag for flag in flags if flag.sensor == sensor]
            actions = [flag.action for flag in sensor_flags]
            if getattr(self, sensor) is None:
                if IMPUTED in actions:
                    raise ValueError(
                        f"{sensor} is null but has an imputed flag; "
                        "imputed needs a value"
                    )
                if not any(
                    flag.issue == MISSING_VALUE and flag.action == LEFT_MISSING
                    for flag in sensor_flags
                ):
                    raise ValueError(
                        f"{sensor} is null but quality_flags has no "
                        f"({sensor}, {MISSING_VALUE}, {LEFT_MISSING}) flag"
                    )
            elif LEFT_MISSING in actions:
                raise ValueError(
                    f"{sensor} has a value but a {LEFT_MISSING} flag in quality_flags"
                )

        # Spec: Reading allOf, last clause (D-03, A2). The verdict is null exactly
        # when the reading carries at least one flag.
        verdict = _field(self, "unusual_operating_condition")
        if flags and verdict is not None:
            raise ValueError(
                "unusual_operating_condition must be null when quality_flags "
                "is not empty"
            )
        if not flags and verdict is None:
            raise ValueError(
                "unusual_operating_condition must be true or false when "
                "quality_flags is empty"
            )
        return self


class DataDriftBase(StrictModel):
    """Base of DataDrift: detected, sensors and since tell the same story."""

    @model_validator(mode="after")
    def _drift_is_consistent(self) -> Self:
        detected = _field(self, "detected")
        sensors = _field(self, "sensors")
        since = _field(self, "since")

        # Model only: the spec's uniqueItems is not enforced by the list type.
        if len(set(sensors)) != len(sensors):
            raise ValueError(f"data_drift.sensors has duplicates: {sensors}")
        # Spec: DataDrift allOf, detected false => sensors maxItems 0 (A3).
        if not detected and sensors:
            raise ValueError("data_drift.sensors must be empty when detected is false")
        # Spec: DataDrift allOf, detected true => sensors minItems 1, since string.
        if detected and not sensors:
            raise ValueError("data_drift.sensors must not be empty when detected")
        if detected and since is None:
            raise ValueError("data_drift.since must be set when detected")
        # Model only: month 13 passes the pattern.
        if since is not None:
            _parse_utc(since)
        return self


class RequestBase(StrictModel):
    """Base of MachineDataRequest: readings are ordered and chunk_id matches.

    The request is only frozen shallowly (see ``StrictModel``): a list inside
    it can be changed after the request was built, which can make it break the
    rules below while ``model_dump_json`` still serialises it without a check.
    Anything that sends a request (the Phase 2 queue and its retries) must get
    the body from ``to_wire_json``, never from ``model_dump_json``.
    """

    def to_wire_json(self) -> str:
        """Serialise the request after validating its current content again.

        Round-trips the request through ``model_validate``, so in-place changes
        made after construction (a reading inserted, a flag added, a drift
        sensor appended) are rejected here instead of reaching C2. For a valid
        request the result equals ``model_dump_json()`` character for
        character.

        Returns:
            The JSON body C2 expects.

        Raises:
            pydantic.ValidationError: If the request no longer satisfies the
                contract rules.
        """
        return type(self).model_validate(self.model_dump()).model_dump_json()

    @model_validator(mode="after")
    def _readings_and_chunk_id_agree(self) -> Self:
        readings = _field(self, "readings")

        # Model only: strictly ascending by parsed instant, so no duplicates.
        instants = [_parse_utc(reading.timestamp) for reading in readings]
        for index in range(1, len(readings)):
            if instants[index] <= instants[index - 1]:
                raise ValueError(
                    "readings must be strictly ascending by timestamp; "
                    f"{readings[index].timestamp} does not follow "
                    f"{readings[index - 1].timestamp}"
                )

        # Model only (D-08): chunk_id is machine_id, a hyphen and the first
        # reading's timestamp. The spec only checks its shape.
        expected = f"{_field(self, 'machine_id')}-{readings[0].timestamp}"
        if _field(self, "chunk_id") != expected:
            raise ValueError(
                f"chunk_id must be machine_id + '-' + first reading timestamp "
                f"({expected!r}), got {_field(self, 'chunk_id')!r}"
            )
        return self
