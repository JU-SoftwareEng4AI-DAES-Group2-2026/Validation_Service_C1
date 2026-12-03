"""Pydantic v2 models for the C1 → C2 drift-annotated chunk payload (schema 1.0)."""

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import polars as pl
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from .detect_and_impute import MACHINE, SENSOR_DATA

SensorName = Literal["temperature", "vibration", "pressure", "rpm", "power"]
OperatingMode = Literal["HIGH_LOAD", "NORMAL", "IDLE", "OVERLOAD"]
QualityIssue = Literal["missing_value", "sensor_spike", "sensor_frozen"]
QualityAction = Literal["imputed", "kept"]

# M001 to M020 only.
MachineId = Annotated[str, Field(pattern=r"^M0(0[1-9]|1[0-9]|20)$")]

# no_drift, outlier, or drift_1, drift_2, ... (new ids are added by retraining).
ConceptDrift = Annotated[str, Field(pattern=r"^(no_drift|outlier|drift_[1-9][0-9]*)$")]

# Cleaned sensor value: a finite number, never null.
SensorValue = Annotated[float, Field(allow_inf_nan=False)]

logger = logging.getLogger("uvicorn.error")

SCHEMA_VERSION: Literal["1.0"] = "1.0"
DEFAULT_MODEL_VERSION = "drift-classifier-v1"
# Used only when the frame has no concept_drift column (no classifier ran):
# clean readings get this, readings with quality flags get null.
PLACEHOLDER_CONCEPT_DRIFT = "no_drift"


def _as_utc(ts: datetime) -> datetime:
    """Make a naive-UTC timestamp aware (never astimezone a naive value)."""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def _is_missing(value: object) -> bool:
    """None and NaN both count as missing; inf is left for the model to reject."""
    return value is None or (isinstance(value, float) and math.isnan(value))


def _require_utc(value: datetime) -> datetime:
    """Reject timestamps that are not in UTC (offset must be zero)."""
    if value.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be UTC, e.g. 2013-09-02T14:00:00Z")
    return value.astimezone(UTC)


def _format_utc(value: datetime) -> str:
    """Serialise as 2013-09-02T14:00:00Z rather than +00:00."""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class StrictModel(BaseModel):
    """Base model: unknown fields are rejected, inf and NaN are not numbers."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class QualityFlag(StrictModel):
    """One quality problem found on one sensor of one reading."""

    sensor: SensorName
    issue: QualityIssue
    action: QualityAction
    # The received value, or null if it was missing.
    original_value: Annotated[float | None, Field(allow_inf_nan=False)]

    @model_validator(mode="after")
    def _missing_value_has_no_original(self) -> "QualityFlag":
        if self.issue == "missing_value" and self.original_value is not None:
            raise ValueError("original_value must be null when issue is missing_value")
        if self.issue != "missing_value" and self.original_value is None:
            raise ValueError(f"original_value is required when issue is {self.issue}")
        return self


class Reading(StrictModel):
    """One hourly reading of one machine, after cleaning."""

    # Example JSON value: "2013-09-02T14:00:00Z"
    timestamp: AwareDatetime
    operating_mode: OperatingMode
    temperature: SensorValue
    vibration: SensorValue
    pressure: SensorValue
    rpm: SensorValue
    power: SensorValue
    # null means the row was skipped because of a quality problem.
    concept_drift: ConceptDrift | None
    quality_flags: list[QualityFlag] = Field(default_factory=list)

    _check_utc = field_validator("timestamp")(_require_utc)

    @field_serializer("timestamp")
    def _serialise_timestamp(self, value: datetime) -> str:
        return _format_utc(value)

    @field_validator("quality_flags")
    @classmethod
    def _one_flag_per_sensor_and_issue(cls, flags: list[QualityFlag]) -> list[QualityFlag]:
        seen = {(f.sensor, f.issue) for f in flags}
        if len(seen) != len(flags):
            raise ValueError("duplicate quality flag for the same sensor and issue")
        return flags


class DataDrift(StrictModel):
    """Chunk-level data drift summary."""

    detected: bool
    # Drifting sensors, empty when none.
    sensors: list[SensorName] = Field(default_factory=list)
    # When drift was first detected, or null.
    since: AwareDatetime | None = None

    _check_utc = field_validator("since")(lambda v: v if v is None else _require_utc(v))

    @field_serializer("since")
    def _serialise_since(self, value: datetime | None) -> str | None:
        return None if value is None else _format_utc(value)

    @model_validator(mode="after")
    def _consistent(self) -> "DataDrift":
        if len(set(self.sensors)) != len(self.sensors):
            raise ValueError("sensors must not contain duplicates")
        if self.detected and not self.sensors:
            raise ValueError("sensors must list at least one sensor when detected is true")
        if not self.detected and (self.sensors or self.since is not None):
            raise ValueError("sensors must be empty and since null when detected is false")
        return self


class DriftChunk(StrictModel):
    """One chunk of cleaned, drift-annotated readings for one machine."""

    schema_version: Literal["1.0"]
    # "{machine_id}-{first timestamp}", e.g. "M006-2013-09-02T14:00:00Z"
    chunk_id: str
    machine_id: MachineId
    # e.g. "drift-classifier-v1"
    model_version: Annotated[str, Field(min_length=1)]
    data_drift: DataDrift
    readings: Annotated[list[Reading], Field(min_length=1)]

    @model_validator(mode="after")
    def _chunk_consistency(self) -> "DriftChunk":
        timestamps = [r.timestamp for r in self.readings]
        if timestamps != sorted(set(timestamps)):
            raise ValueError("readings must have unique timestamps in ascending order")

        expected_id = f"{self.machine_id}-{_format_utc(timestamps[0])}"
        if self.chunk_id != expected_id:
            raise ValueError(f"chunk_id must be {expected_id!r}")
        return self


def _reading(row: dict, has_concept_drift: bool) -> Reading:
    """Map one imputed row to a Reading, column by column (labels never pass, M6)."""
    flags = [QualityFlag.model_validate(flag) for flag in row["quality_flags"]]
    if has_concept_drift:
        concept_drift = row["concept_drift"]
    else:
        concept_drift = None if flags else PLACEHOLDER_CONCEPT_DRIFT
    return Reading(
        timestamp=_as_utc(row["timestamp"]),
        operating_mode=row["operating_mode"],
        temperature=row["temperature"],
        vibration=row["vibration"],
        pressure=row["pressure"],
        rpm=row["rpm"],
        power=row["power"],
        concept_drift=concept_drift,
        quality_flags=flags,
    )


def build_c2_requests(
    imputed: pl.DataFrame,
    model_version: str = DEFAULT_MODEL_VERSION,
    data_drift: dict[str, DataDrift] | None = None,
) -> list[DriftChunk]:
    """Build one DriftChunk per machine from the imputed chunk frame.

    Args:
        imputed: Output of ``detect_and_impute`` or ``detect_remove_and_impute``:
            the sensor columns, ``timestamp``, ``operating_mode`` and the
            ``quality_flags`` list column. An optional ``concept_drift`` column
            (from the drift classifier) is used when present. Not modified.
        model_version: Value for ``model_version`` in every chunk.
        data_drift: Optional drift summary per machine_id; machines not listed
            get ``detected: false`` with no sensors.

    Returns:
        One validated chunk per machine, ordered by machine_id, readings sorted
        by timestamp, ``chunk_id`` = ``{machine_id}-{first timestamp}``.
        Machines whose every reading was skipped are left out. An empty frame
        gives an empty list.

    Raises:
        ValueError: If a required column is missing.
        pydantic.ValidationError: If a built chunk breaks a schema rule, for
            example an infinite value or a machine id outside M001-M020.
    """
    required = {MACHINE, "timestamp", "operating_mode", *SENSOR_DATA, "quality_flags"}
    missing_columns = required - set(imputed.columns)
    if missing_columns:
        raise ValueError(f"imputed frame lacks columns: {sorted(missing_columns)}")
    if imputed.height == 0:
        return []

    has_concept_drift = "concept_drift" in imputed.columns
    drift_by_machine = data_drift or {}
    chunks: list[DriftChunk] = []
    ordered = imputed.sort(MACHINE, "timestamp", maintain_order=True)
    for part in ordered.partition_by(MACHINE, maintain_order=True):
        machine_id = part[MACHINE][0]
        readings = []
        for row in part.to_dicts():
            # The schema needs a number for every sensor. A sensor the pipeline
            # could not fill (action "not_imputed": no reading for it in the
            # whole chunk) cannot be sent, so the row is skipped. The log has
            # ids only, never sensor values.
            still_null = [s for s in SENSOR_DATA if _is_missing(row[s])]
            if still_null:
                logger.warning(
                    "C2 payload: skipped reading machine=%s timestamp=%s still_null=%s",
                    machine_id,
                    _format_utc(_as_utc(row["timestamp"])),
                    still_null,
                )
                continue
            readings.append(_reading(row, has_concept_drift))
        if not readings:
            continue
        chunks.append(
            DriftChunk(
                schema_version=SCHEMA_VERSION,
                chunk_id=f"{machine_id}-{_format_utc(readings[0].timestamp)}",
                machine_id=machine_id,
                model_version=model_version,
                # A new object per chunk so the sensors list is never shared.
                data_drift=drift_by_machine.get(machine_id) or DataDrift(detected=False, sensors=[], since=None),
                readings=readings,
            )
        )
    return chunks
