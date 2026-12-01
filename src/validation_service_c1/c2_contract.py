"""Builder for the C2 v2 request: one MachineDataRequest per machine per chunk.

C1 forwards cleaned data to C2 as ``MachineDataRequest`` objects. The models are
generated from docs/c2-openapi.yaml (see ``c2_client``), so the builder never
declares the wire shape itself. The ``chunk_id`` that identifies a chunk is part
of the body (``{machine_id}-{earliest reading timestamp}``) and can also go in
logs and the optional ``X-Chunk-Id`` header.
"""

import math
from datetime import UTC, datetime
from typing import Literal, get_args

import polars as pl

from .c2_client.models import DataDrift, MachineDataRequest, QualityFlag, Reading
from .detect_and_impute import MACHINE, SENSOR_DATA, SensorName

# The v2 constants C2 expects. MODEL_VERSION stays as in C2's example until a real
# model exists (D-04).
SCHEMA_VERSION: Literal["1.0"] = "1.0"
MODEL_VERSION = "c1-unusual-condition"
# No anomaly detector exists yet, so a reading without quality flags is reported as
# not unusual (False) and a flagged one as unknown (null) (D-03).
PLACEHOLDER_UNUSUAL_OPERATING_CONDITION = False

# ISO-8601 UTC with a Z suffix; microseconds only when non-zero. It describes the
# output of format_utc and equals the pattern in docs/c2-openapi.yaml (a test
# compares the two).
UTC_TIMESTAMP_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"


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
            flag column, is missing, or if a flag column is not Boolean or
            contains nulls.
        pydantic.ValidationError: If a built request breaks a contract rule,
            for example an infinite sensor value.
    """
    # The *_imputed columns are required: without them an imputed value would be
    # sent as an observed one and its quality flag silently lost.
    flag_columns = [f"{sensor}_imputed" for sensor in SENSOR_DATA]
    required = {MACHINE, "timestamp", "operating_mode", *SENSOR_DATA, *flag_columns}
    missing_columns = required - set(imputed.columns)
    if missing_columns:
        raise ValueError(f"imputed frame lacks columns: {sorted(missing_columns)}")
    # Present is not enough. A null flag is falsy, so an imputed value would go
    # out as observed; a String such as "false" is truthy, so an observed value
    # would get a spurious imputed flag.
    not_boolean = [c for c in flag_columns if imputed.schema[c] != pl.Boolean]
    if not_boolean:
        raise ValueError(f"imputed flag columns must be Boolean: {not_boolean}")
    null_counts = imputed.select(flag_columns).null_count().row(0, named=True)
    with_nulls = [column for column, count in null_counts.items() if count]
    if with_nulls:
        raise ValueError(f"imputed flag columns must not contain nulls: {with_nulls}")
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
