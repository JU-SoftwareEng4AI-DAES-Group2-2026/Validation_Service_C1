import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SensorRecord(BaseModel):
    """Define and validate one machine's record at one point in time for incoming sensor data."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
    )

    # Parse the supplied timestamp into a Python datetime.
    # Example JSON value: "2012-01-14T00:00:00"
    timestamp: datetime

    # Identify the machine that produced this record.
    # Require at least one character, so an empty string is rejected.
    machine_id: str = Field(min_length=1)

    # Accept only these operating modes, using the issue's exact spelling.
    operating_mode: Literal[
        "HIGH_LOAD",
        "NORMAL",
        "IDLE",
        "OVERLOAD",
    ]

    temperature: float | None
    vibration: float | None
    pressure: float | None
    rpm: float | None
    power: float | None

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
    Records may come from different machines.Require at least one record, rejecting {"records": []}
    Validates a chunk of incoming sensor readings"""

    model_config = ConfigDict(extra="forbid")
    records: list[SensorRecord] = Field(min_length=1)


class QualityIssue(BaseModel):
    """Describe an individual sensor data quality issue."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
    )

    timestamp: datetime

    sensor: Literal[
        "temperature",
        "vibration",
        "pressure",
        "rpm",
        "power",
    ]

    issue: Literal[
        "missing_value",
        "sensor_spike",
        "sensor_frozen",
    ]

    action: Literal[
        "imputed",
        "not_imputed",
    ]

    original_value: float | None
    processed_value: float | None


class QualitySummary(BaseModel):
    """Define aggregated data quality metrics."""

    model_config = ConfigDict(extra="forbid")

    total_processed_records: int = Field(ge=0)

    # Detected quality problems.
    missing_values: int = Field(ge=0)
    frozen_values: int = Field(ge=0)
    spike_values: int = Field(ge=0)
    corrupted_measurements: int = Field(ge=0)

    # Imputation results.
    imputed_measurements: int = Field(ge=0)
    unresolved_missing_values: int = Field(ge=0)

    # ML classification results.
    unusual_operating_conditions: int = Field(ge=0)
    unevaluated_records: int = Field(ge=0)


class QualityReport(BaseModel):
    """Define the complete data quality report."""

    model_config = ConfigDict(extra="forbid")

    machine_id: str = Field(min_length=1)
    start_time: datetime
    end_time: datetime
    model_versions: list[str] = Field(min_length=1)

    summary: QualitySummary

    quality_issues: list[QualityIssue] | None = None
