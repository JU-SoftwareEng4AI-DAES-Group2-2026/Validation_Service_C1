"""Map processed C1 readings to database models."""

import math
from datetime import UTC, datetime

import polars as pl

from validation_service_c1.c2_schema import (
    DEFAULT_MODEL_VERSION,
    DriftChunk,
)

from .database_schema import ProcessedReading


def normalise_timestamp(timestamp: datetime) -> datetime:
    """Convert a timestamp to a timezone-naive UTC timestamp.

    Args:
        timestamp: Timestamp of the sensor reading.

    Returns:
        Timestamp in UTC without timezone information.
    """
    if timestamp.tzinfo is not None:
        return timestamp.astimezone(UTC).replace(tzinfo=None)

    return timestamp


def normalise_sensor_value(value: float | None) -> float | None:
    """Convert missing sensor measurements to database null values.

    Args:
        value: Processed sensor measurement.

    Returns:
        Sensor measurement or None when missing.
    """
    if value is None or math.isnan(value):
        return None

    return value


def map_processed_readings(
    imputed: pl.DataFrame,
    chunks: list[DriftChunk],
    model_version: str = DEFAULT_MODEL_VERSION,
) -> list[ProcessedReading]:
    """Map all processed sensor readings to database models.

    Preserve processed sensor measurements, quality flags,
    model information and chunk identifiers, including readings
    that cannot be forwarded to C2.

    Args:
        imputed: DataFrame containing all processed readings.
        chunks: Outgoing chunks prepared for C2.
        model_version: Version of the model used for processing.

    Returns:
        Database models representing all processed readings.
    """
    processed_readings: list[ProcessedReading] = []

    chunks_by_machine = {chunk.machine_id: chunk for chunk in chunks}

    ordered = imputed.sort("machine_id", "timestamp")

    for machine_data in ordered.partition_by("machine_id", maintain_order=True):
        machine_id = machine_data["machine_id"][0]
        chunk = chunks_by_machine.get(machine_id)

        first_timestamp = normalise_timestamp(machine_data["timestamp"][0])

        chunk_id = (
            chunk.chunk_id
            if chunk is not None
            else f"{machine_id}-{first_timestamp.isoformat()}Z"
        )

        for row in machine_data.to_dicts():
            quality_flags = row["quality_flags"]

            unusual_condition = (
                None if quality_flags else row.get("unusual_operating_condition")
            )

            reading = ProcessedReading(
                machine_id=machine_id,
                timestamp=normalise_timestamp(row["timestamp"]),
                operating_mode=row["operating_mode"],
                temperature=normalise_sensor_value(row["temperature"]),
                vibration=normalise_sensor_value(row["vibration"]),
                pressure=normalise_sensor_value(row["pressure"]),
                rpm=normalise_sensor_value(row["rpm"]),
                power=normalise_sensor_value(row["power"]),
                unusual_operating_condition=unusual_condition,
                quality_flags=quality_flags,
                chunk_id=chunk_id,
                model_version=(
                    chunk.model_version if chunk is not None else model_version
                ),
                delivered_to_c2=False,
            )

            processed_readings.append(reading)

    return processed_readings
