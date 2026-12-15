"""SQLAlchemy database models for the C1 validation service.

Define the structure of our PostgreSQL database tables using
Python classes instead of manually writing SQL statements.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Double, Integer, Text, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .database_connection import Base


class SensorReading(Base):
    """Represent an original sensor reading from the dataset.

    Stores raw sensor measurements, operating conditions,
    anomaly labels, failure information and maintenance information.
    Supports missing measurements and unavailable anomaly types.
    """

    __tablename__ = "sensor_readings"

    # Composite primary key
    machine_id: Mapped[str] = mapped_column(Text, primary_key=True, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        primary_key=True,
        nullable=False,
    )

    # Operating conditions
    operating_mode: Mapped[str] = mapped_column(Text, nullable=False)

    # Raw sensor measurements
    temperature: Mapped[float | None] = mapped_column(Double, nullable=True)
    vibration: Mapped[float | None] = mapped_column(Double, nullable=True)
    pressure: Mapped[float | None] = mapped_column(Double, nullable=True)
    rpm: Mapped[float | None] = mapped_column(Double, nullable=True)
    power: Mapped[float | None] = mapped_column(Double, nullable=True)

    # Anomaly and failure information
    anomaly: Mapped[bool] = mapped_column(Boolean, nullable=False)
    anomaly_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_probability_gt: Mapped[float] = mapped_column(Double, nullable=False)
    failure_in_7_days: Mapped[bool] = mapped_column(Boolean, nullable=False)
    remaining_useful_life_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    failure_type: Mapped[str] = mapped_column(Text, nullable=False)

    # Maintenance information
    important_features: Mapped[str] = mapped_column(Text, nullable=False)
    maintenance_action: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(Text, nullable=False)

    # Concept drift label
    concept_drift_active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ProcessedReading(Base):
    """Represent a sensor reading processed by the C1 service.

    Stores processed sensor measurements, quality flags,
    unusual operating conditions and processing metadata.
    Supports unresolved missing sensor measurements.
    """

    __tablename__ = "processed_readings"

    # Composite primary key
    machine_id: Mapped[str] = mapped_column(Text, primary_key=True, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        primary_key=True,
        nullable=False,
    )
    model_version: Mapped[str] = mapped_column(Text, primary_key=True, nullable=False)

    # Operating conditions
    operating_mode: Mapped[str] = mapped_column(Text, nullable=False)

    # Processed sensor measurements
    temperature: Mapped[float | None] = mapped_column(Double, nullable=True)
    vibration: Mapped[float | None] = mapped_column(Double, nullable=True)
    pressure: Mapped[float | None] = mapped_column(Double, nullable=True)
    rpm: Mapped[float | None] = mapped_column(Double, nullable=True)
    power: Mapped[float | None] = mapped_column(Double, nullable=True)

    # Data quality and anomaly detection results
    unusual_operating_condition: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    quality_flags: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True),
        nullable=False,
    )

    # Processing metadata
    chunk_id: Mapped[str] = mapped_column(Text, nullable=False)

    # Allows us to identify readings that have not been successfully delivered to C2.

    delivered_to_c2: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=false(),
    )

    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
