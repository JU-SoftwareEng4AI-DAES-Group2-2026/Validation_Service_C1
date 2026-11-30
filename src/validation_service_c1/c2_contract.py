"""C2 draft v0.1 request model and the per-machine payload builder.

C1 forwards cleaned data to C2 as one request per machine:
``{machine_id, sensor_readings[]}``. The ``chunk_id`` that identifies a chunk
travels only as the ``X-Chunk-Id`` header and in logs, never in the body.
"""

import hashlib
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

from .detect_and_impute import MACHINE, SENSOR_DATA, SensorName
from .schema import MACHINE_ID_PATTERN, OperatingMode

# Quality flags C2's draft accepts. Only "missing_value" is ever emitted: spike
# and drift detection (M3/M4) do not exist yet, so those two stay unreachable.
FlagName = Literal["missing_value", "value_spike", "sensor_drift"]
MISSING_VALUE: FlagName = "missing_value"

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


def make_chunk_id(request: C2Request) -> str:
    """Identify one request by machine, first timestamp and a digest of its content.

    The digest is over the canonical body (sorted keys, no whitespace), so equal
    content always gets the same id and a longer or corrected resend gets a new
    one. A C2 that deduplicates on the id therefore cannot drop changed data.

    Args:
        request: The request the id will accompany.

    Returns:
        ``{machine_id}-{first timestamp}-{12 hex chars}``; header-safe.
    """
    canonical = json.dumps(
        request.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f"{request.machine_id}-{request.sensor_readings[0].timestamp}-{digest}"


def _reading(row: dict) -> SensorReading:
    """Map one imputed row to a reading, column by column (never pass through)."""
    values: dict[str, float | None] = {}
    flags: dict[SensorName, list[FlagName]] = {}
    for sensor in get_args(SensorName):
        value = row[sensor]
        # NaN is treated as missing and sent as null; inf is left for the model
        # to reject so a builder bug fails loudly.
        is_nan = isinstance(value, float) and math.isnan(value)
        if is_nan:
            value = None
        if row[f"{sensor}_imputed"] or value is None:
            flags[sensor] = [MISSING_VALUE]
        values[sensor] = value
    return SensorReading(
        timestamp=format_utc(row["timestamp"]),
        operating_mode=row["operating_mode"],
        temperature=values["temperature"],
        vibration=values["vibration"],
        pressure=values["pressure"],
        rpm=values["rpm"],
        power=values["power"],
        flags=flags,
    )


def build_c2_requests(imputed: pl.DataFrame) -> list[C2Payload]:
    """Build one C2 request per machine from the imputed chunk frame.

    Args:
        imputed: Output of ``detect_and_impute`` (sensor columns plus
            ``<sensor>_imputed`` flags, all required). It is not modified.

    Raises:
        ValueError: If a required column, including any ``<sensor>_imputed``
            flag column, is missing.

    Returns:
        One payload per machine ordered by machine_id, each with readings sorted
        by UTC timestamp; an empty frame gives an empty list.
    """
    # The *_imputed columns are required: without them an imputed value would be
    # sent as an observed one and the missing_value flag silently lost.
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
    payloads = []
    ordered = imputed.sort(MACHINE, "timestamp", maintain_order=True)
    for part in ordered.partition_by(MACHINE, maintain_order=True):
        rows = part.to_dicts()
        readings = [_reading(row) for row in rows]
        request = C2Request(machine_id=rows[0][MACHINE], sensor_readings=readings)
        payloads.append(C2Payload(chunk_id=make_chunk_id(request), request=request))
    return payloads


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
