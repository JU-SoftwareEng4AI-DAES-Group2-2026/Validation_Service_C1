"""C2 draft v0.1 request model and the per-machine payload builder.

C1 forwards cleaned data to C2 as one request per machine:
``{machine_id, sensor_readings[]}``. The ``chunk_id`` that identifies a chunk
travels only as the ``X-Chunk-Id`` header and in logs, never in the body.
"""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal, Self, get_args

import polars as pl
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from pydantic.config import JsonDict

from .c2_client.models import DataDrift, MachineDataRequest, QualityFlag, Reading
from .detect_and_impute import MACHINE, SENSOR_DATA, SensorName
from .schema import MACHINE_ID_PATTERN, OperatingMode

# Quality flags C2's draft accepts. Only "missing_value" is ever emitted: spike
# and drift detection (M3/M4) do not exist yet, so those two stay unreachable.
FlagName = Literal["missing_value", "value_spike", "sensor_drift"]
MISSING_VALUE: FlagName = "missing_value"

# The v2 constants C2 expects. MODEL_VERSION stays as in C2's example until a real
# model exists (D-04).
SCHEMA_VERSION: Literal["1.0"] = "1.0"
MODEL_VERSION = "c1-unusual-condition"
# No anomaly detector exists yet, so a reading without quality flags is reported as
# not unusual (False) and a flagged one as unknown (null) (D-03).
PLACEHOLDER_UNUSUAL_OPERATING_CONDITION = False

# ISO-8601 UTC with a Z suffix; microseconds only when non-zero.
UTC_TIMESTAMP_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"


def _check_timestamp(value: str) -> str:
    """Reject calendar-invalid instants the pattern alone lets through (month 13)."""
    try:
        datetime.fromisoformat(value[:-1])
    except ValueError as exc:
        raise ValueError(f"{value!r} is not a valid UTC timestamp") from exc
    return value


def _no_duplicate_flags(flags: list[FlagName]) -> list[FlagName]:
    """Reject a flag repeated within one sensor's list."""
    if len(set(flags)) != len(flags):
        raise ValueError(f"duplicate flags: {flags}")
    return flags


UtcTimestamp = Annotated[
    str, Field(pattern=UTC_TIMESTAMP_PATTERN), AfterValidator(_check_timestamp)
]
MachineId = Annotated[str, Field(pattern=MACHINE_ID_PATTERN)]
FlagList = Annotated[
    list[FlagName],
    Field(min_length=1, json_schema_extra={"uniqueItems": True}),
    AfterValidator(_no_duplicate_flags),
]


def _reading_schema_extra(schema: JsonDict) -> None:
    """State "null => missing_value" in JSON Schema: one if/then clause per sensor."""
    schema["allOf"] = [
        {
            "if": {"properties": {sensor: {"type": "null"}}, "required": [sensor]},
            "then": {
                "properties": {
                    "flags": {
                        "properties": {sensor: {"contains": {"const": MISSING_VALUE}}},
                        "required": [sensor],
                    }
                }
            },
        }
        for sensor in get_args(SensorName)
    ]


class SensorReading(BaseModel):
    """One timestamped reading of one machine, as C2 receives it.

    Field order is the body key order. A sensor value may be null only together
    with a missing_value flag for that sensor.
    """

    # strict stops lax coercion such as "1500" -> 1500.0.
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        strict=True,
        json_schema_extra=_reading_schema_extra,
    )

    timestamp: UtcTimestamp
    operating_mode: OperatingMode
    # Null is allowed only together with a missing_value flag (D-05).
    temperature: float | None
    vibration: float | None
    pressure: float | None
    rpm: float | None
    power: float | None
    flags: dict[SensorName, FlagList]

    @model_validator(mode="after")
    def _null_requires_missing_value(self) -> Self:
        """A null sensor value must carry missing_value in its flags (D-02)."""
        for sensor in get_args(SensorName):
            if getattr(self, sensor) is None and MISSING_VALUE not in self.flags.get(
                sensor, []
            ):
                raise ValueError(
                    f"{sensor} is null but flags.{sensor} lacks 'missing_value'"
                )
        return self


class C2Request(BaseModel):
    """The request body for one machine: its id and its readings."""

    model_config = ConfigDict(extra="forbid")

    machine_id: MachineId
    # C2's draft does not say whether an empty list is valid; we never send one.
    sensor_readings: list[SensorReading] = Field(min_length=1)


@dataclass(frozen=True)
class C2Payload:
    """A request plus the chunk_id that identifies it.

    Phase 2 sends ``body`` and puts ``chunk_id`` in the X-Chunk-Id header.
    ``extra="forbid"`` on the request makes it impossible to smuggle chunk_id
    into the body.
    """

    chunk_id: str
    request: C2Request

    @property
    def body(self) -> dict:
        """The JSON-ready request body (never contains chunk_id)."""
        return self.request.model_dump(mode="json")


def format_utc(ts: datetime) -> str:
    """Format a naive-UTC (or aware) datetime as ISO-8601 UTC with a Z suffix.

    Args:
        ts: A naive value (already UTC) or a timezone-aware one.

    Returns:
        E.g. ``2014-01-14T10:00:00Z``; microseconds appear only when non-zero.
    """
    # Never call astimezone on a naive value: it would apply the host's zone.
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    return ts.isoformat() + "Z"


def _quality_flags(row: dict) -> list[QualityFlag]:
    """List the quality flags of one imputed row, in sensor order (D-07).

    Flags come only from the ``<sensor>_imputed`` column, None and NaN, never from
    comparing values: an imputed value can equal an observed one.
    """
    flags = []
    # get_args(SensorName) rather than SENSOR_DATA: its list[str] type does not
    # satisfy the generated Literal field of QualityFlag.sensor for ty.
    for sensor in get_args(SensorName):
        value = row[sensor]
        # NaN is treated as missing (Pitfall 7); inf is passed through so the
        # model rejects it loudly.
        if value is None or (isinstance(value, float) and math.isnan(value)):
            action = "left_missing"  # no value to send: nothing could fill it (D-06)
        elif row[f"{sensor}_imputed"]:
            action = "imputed"  # the value is C1's median, not a measurement (D-05)
        else:
            continue
        flags.append(
            QualityFlag(
                sensor=sensor,
                issue="missing_value",
                action=action,
                original_value=None,
            )
        )
    return flags


def _reading(row: dict) -> Reading:
    """Map one imputed row to a reading, column by column (never pass through).

    Passing the row through would let label columns reach C2 (M6); extra="forbid"
    on the model backs this up.
    """
    values: dict[str, float | None] = {}
    for sensor in get_args(SensorName):
        value = row[sensor]
        is_nan = isinstance(value, float) and math.isnan(value)
        values[sensor] = None if is_nan else value
    flags = _quality_flags(row)
    return Reading(
        timestamp=format_utc(row["timestamp"]),
        operating_mode=row["operating_mode"],
        temperature=values["temperature"],
        vibration=values["vibration"],
        pressure=values["pressure"],
        rpm=values["rpm"],
        power=values["power"],
        unusual_operating_condition=(
            None if flags else PLACEHOLDER_UNUSUAL_OPERATING_CONDITION
        ),
        quality_flags=flags,
    )


def build_c2_requests(imputed: pl.DataFrame) -> list[MachineDataRequest]:
    """Build one C2 v2 request per machine from the imputed chunk frame.

    Args:
        imputed: Output of ``detect_and_impute`` (sensor columns plus
            ``<sensor>_imputed`` flags, all required). It is not modified.

    Returns:
        One validated request per machine ordered by machine_id, each with its
        readings sorted by UTC instant and a ``chunk_id`` of
        ``{machine_id}-{earliest reading timestamp}``; an empty frame gives an
        empty list. A chunk spanning several days is still one request per
        machine (D-10).

    Raises:
        ValueError: If a required column, including any ``<sensor>_imputed``
            flag column, is missing.
        pydantic.ValidationError: If a built request breaks a contract rule,
            for example an infinite sensor value.
    """
    # The *_imputed columns are required: without them an imputed value would be
    # sent as an observed one and its quality flag silently lost.
    required = {
        MACHINE,
        "timestamp",
        "operating_mode",
        *SENSOR_DATA,
        *(f"{sensor}_imputed" for sensor in SENSOR_DATA),
    }
    missing_columns = required - set(imputed.columns)
    if missing_columns:
        raise ValueError(f"imputed frame lacks columns: {sorted(missing_columns)}")
    if imputed.height == 0:
        return []
    requests = []
    ordered = imputed.sort(MACHINE, "timestamp", maintain_order=True)
    for part in ordered.partition_by(MACHINE, maintain_order=True):
        readings = [_reading(row) for row in part.to_dicts()]
        machine_id = part[MACHINE][0]
        requests.append(
            MachineDataRequest(
                schema_version=SCHEMA_VERSION,
                chunk_id=f"{machine_id}-{readings[0].timestamp}",
                machine_id=machine_id,
                model_version=MODEL_VERSION,
                # A new object per request: its sensors list must not be shared.
                data_drift=DataDrift(detected=False, sensors=[], since=None),
                readings=readings,
            )
        )
    return requests


def render_schema() -> str:
    """Render the C2 request as a JSON Schema 2020-12 document.

    Returns:
        Pretty-printed JSON ending with a newline. Output is deterministic, so a
        committed copy can be compared byte for byte.
    """
    document = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **C2Request.model_json_schema(),
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"
