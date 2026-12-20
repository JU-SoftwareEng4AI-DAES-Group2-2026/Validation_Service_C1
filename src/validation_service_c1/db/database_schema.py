"""SQLModel database models for the C1 validation service.

Each class is one table. The column types are set explicitly (Text, Double,
timezone-naive DateTime, JSONB) so the tables match the PostgreSQL schema the
Alembic migrations in db/migrations create. After changing a model, add a
migration: see db/README.md.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Double, Text, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# Every column is NOT NULL unless its type allows None. SQLModel would otherwise
# use VARCHAR for str and FLOAT for float; Text and Double match the database.
NAIVE_DATETIME = DateTime(timezone=False)


class SensorReading(SQLModel, table=True):
    """Represent an original sensor reading from the dataset.

    Stores raw sensor measurements, operating conditions,
    anomaly labels, failure information and maintenance information.
    Supports missing measurements and unavailable anomaly types.
    """

    __tablename__ = "sensor_readings"

    # Composite primary key
    machine_id: str = Field(primary_key=True, sa_type=Text)
    timestamp: datetime = Field(primary_key=True, sa_type=NAIVE_DATETIME)

    # Operating conditions
    operating_mode: str = Field(sa_type=Text)

    # Raw sensor measurements
    temperature: float | None = Field(default=None, sa_type=Double)
    vibration: float | None = Field(default=None, sa_type=Double)
    pressure: float | None = Field(default=None, sa_type=Double)
    rpm: float | None = Field(default=None, sa_type=Double)
    power: float | None = Field(default=None, sa_type=Double)

    # Anomaly and failure information (labels: never model features, M6)
    anomaly: bool
    anomaly_type: str | None = Field(default=None, sa_type=Text)
    failure_probability_gt: float = Field(sa_type=Double)
    failure_in_7_days: bool
    remaining_useful_life_hours: int
    failure_type: str = Field(sa_type=Text)

    # Maintenance information
    important_features: str = Field(sa_type=Text)
    maintenance_action: str = Field(sa_type=Text)
    priority: str = Field(sa_type=Text)

    # Concept drift label
    concept_drift_active: bool

    # False for new rows; the server default also fills the rows that already exist
    # when the migration adds this column.
    successfully_send_to_c2: bool = Field(default=False, sa_column_kwargs={"server_default": false()})


class ProcessedReading(SQLModel, table=True):
    """Represent a sensor reading processed by the C1 service.

    Stores processed sensor measurements, quality flags,
    unusual operating conditions and processing metadata.
    Supports unresolved missing sensor measurements.
    """

    __tablename__ = "processed_readings"

    # Composite primary key
    machine_id: str = Field(primary_key=True, sa_type=Text)
    timestamp: datetime = Field(primary_key=True, sa_type=NAIVE_DATETIME)
    model_version: str = Field(primary_key=True, sa_type=Text)

    # Operating conditions
    operating_mode: str = Field(sa_type=Text)

    # Processed sensor measurements
    temperature: float | None = Field(default=None, sa_type=Double)
    vibration: float | None = Field(default=None, sa_type=Double)
    pressure: float | None = Field(default=None, sa_type=Double)
    rpm: float | None = Field(default=None, sa_type=Double)
    power: float | None = Field(default=None, sa_type=Double)

    # Data quality and anomaly detection results
    unusual_operating_condition: bool | None = None
    # JSONB on PostgreSQL; plain JSON elsewhere so the tests can use SQLite.
    quality_flags: list[dict[str, Any]] = Field(
        sa_column=Column(
            JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"),
            nullable=False,
        )
    )

    # Processing metadata
    chunk_id: str = Field(sa_type=Text)

    # Allows us to identify readings that have not been successfully delivered to C2.
    delivered_to_c2: bool = Field(default=False, sa_column_kwargs={"server_default": false()})

    # Set by the database on insert; None only on an object not yet stored.
    processed_at: datetime | None = Field(
        default=None,
        nullable=False,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now()},
    )
