import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

# The one definition of the operating modes, shared with the C2 model (D-04). Keep
# this value order: the 422 message for a bad mode lists the values in it.
OperatingMode = Literal["HIGH_LOAD", "NORMAL", "IDLE", "OVERLOAD"]

# Exactly M001-M020, strict match: near-miss spellings are rejected rather than
# normalised. Shared with the C2 model; SensorObservation in data_validation.py
# keeps its own M001-M999 rule (D-12).
MACHINE_ID_PATTERN = r"^M0(0[1-9]|1[0-9]|20)$"


class SensorRecord(BaseModel):
    """Define and validate one machine's record at one point in time."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
    )

    # Parse the supplied timestamp into a Python datetime.
    # Example JSON value: "2012-01-14T00:00:00"
    timestamp: datetime

    # Identify the machine that produced this record.
    # Only M001 to M020 are accepted; anything else (including "") is rejected.
    machine_id: str = Field(pattern=MACHINE_ID_PATTERN)

    # Accept only these operating modes, using the issue's exact spelling.
    operating_mode: OperatingMode

    temperature: float | None
    vibration: float | None
    pressure: float | None
    rpm: float | None
    power: float | None

    @field_validator("timestamp", mode="after")
    @classmethod
    def _to_naive_utc(cls, value: datetime) -> datetime:
        """
        Aware input is converted to UTC and made naive; naive input is returned
        unchanged because it is already treated as UTC. The naive guard matters:
        astimezone on a naive datetime would apply the host's local zone.
        """
        if value.tzinfo is None:
            return value
        try:
            return value.astimezone(UTC).replace(tzinfo=None)
        except OverflowError as exc:
            # Near datetime.min/max the UTC instant is not representable. Pydantic
            # only turns ValueError into a 422, so an OverflowError would be a 500.
            raise ValueError("timestamp is outside the supported UTC range") from exc

    @field_validator("operating_mode", mode="before")
    @classmethod
    def _normalise_operating_mode(cls, value):
        """
        Accept common spellings and convert them to the dataset's form:
            " high_load " / "high load" / "High-Load" -> "HIGH_LOAD"
            "normal load"                             -> "NORMAL"  (PDF spelling)
        Non-strings are returned unchanged so pydantic reports the type error.
        """
        if not isinstance(value, str):
            return value
        cleaned = re.sub(r"[\s\-]+", "_", value.strip()).upper()
        return "NORMAL" if cleaned == "NORMAL_LOAD" else cleaned


class SensorBatch(BaseModel):
    """Define a request containing one or more sensor records.Validate every item using SensorRecord.
    Records may come from different machines.Require at least one record, rejecting {"records": []}"""

    model_config = ConfigDict(extra="forbid")
    records: list[SensorRecord] = Field(min_length=1)

    @field_validator("records", mode="after")
    @classmethod
    def _no_duplicate_readings(cls, records: list[SensorRecord]) -> list[SensorRecord]:
        """
        Reject one machine at one UTC instant appearing twice in a chunk, whatever
        the timestamp spelling. One pass with a dict, so the check is O(n).
        """
        seen: dict[tuple[str, datetime], int] = {}
        for index, record in enumerate(records):
            key = (record.machine_id, record.timestamp)
            if key in seen:
                raise PydanticCustomError(
                    "duplicate_reading",
                    "records {first} and {second} repeat machine {machine} "
                    "at {instant}Z",
                    {
                        "first": seen[key],
                        "second": index,
                        "machine": record.machine_id,
                        "instant": record.timestamp.isoformat(),
                    },
                )
            seen[key] = index
        return records
