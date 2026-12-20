import logging

from sqlalchemy import update
from sqlalchemy.dialects import postgresql, sqlite
from sqlmodel import col

from validation_service_c1.c2_schema import DriftChunk
from validation_service_c1.db.database_connection import SessionLocal
from validation_service_c1.db.database_schema import ProcessedReading
from validation_service_c1.db.db_processed_readings import normalise_timestamp

PRIMARY_KEY = ["machine_id", "timestamp", "model_version"]


def _insert_ignoring_duplicates(dialect_name: str) -> postgresql.Insert | sqlite.Insert:
    """INSERT ... ON CONFLICT DO NOTHING for PostgreSQL (service) or SQLite (tests).

    Both dialects support the same clause, but SQLAlchemy builds it per dialect.
    """
    dialect = sqlite if dialect_name == "sqlite" else postgresql
    return dialect.insert(ProcessedReading).on_conflict_do_nothing(index_elements=PRIMARY_KEY)


logger = logging.getLogger(__name__)


def save_processed_readings(
    readings: list[ProcessedReading],
) -> None:
    """Store processed sensor readings in the database.

    Saves processed readings within a single database transaction.
    Existing readings with the same machine ID, timestamp and model
    version are ignored to prevent duplicate records.

    If the database is not configured, persistence is skipped.

    Args:
        readings: List of mapped ProcessedReading database objects.

    Returns:
        None.

    Raises:
        SQLAlchemyError: If the configured database operation fails.
    """
    if not readings:
        return

    # Skip persistence when the database is not configured.
    if SessionLocal is None:
        logger.warning(
            "Database is not configured. Skipping persistence of %s processed readings.",
            len(readings),
        )
        return

    rows = [
        {
            "machine_id": reading.machine_id,
            "timestamp": reading.timestamp,
            "operating_mode": reading.operating_mode,
            "temperature": reading.temperature,
            "vibration": reading.vibration,
            "pressure": reading.pressure,
            "rpm": reading.rpm,
            "power": reading.power,
            "unusual_operating_condition": (reading.unusual_operating_condition),
            "quality_flags": reading.quality_flags,
            "chunk_id": reading.chunk_id,
            "model_version": reading.model_version,
            "delivered_to_c2": reading.delivered_to_c2,
        }
        for reading in readings
    ]

    with SessionLocal.begin() as session:
        statement = _insert_ignoring_duplicates(session.get_bind().dialect.name)
        session.execute(statement, rows)


def mark_readings_as_delivered(chunk: DriftChunk) -> None:
    """Update the delivery status of successfully forwarded readings.

    Updates only the processed readings included in the chunk
    successfully delivered to C2.

    If the database is not configured, the delivery status update
    is skipped.

    Args:
        chunk: The chunk successfully delivered to C2.

    Returns:
        None.

    Raises:
        SQLAlchemyError: If the configured database operation fails.
    """
    # Skip the delivery status update when no database is configured.
    if SessionLocal is None:
        logger.warning(
            "Database is not configured. Skipping delivery status update for chunk %s.",
            chunk.chunk_id,
        )
        return

    timestamps = [normalise_timestamp(reading.timestamp) for reading in chunk.readings]

    statement = (
        update(ProcessedReading)
        .where(
            # col(): SQLModel types attributes as plain values; col() gives the column.
            col(ProcessedReading.machine_id) == chunk.machine_id,
            col(ProcessedReading.model_version) == chunk.model_version,
            col(ProcessedReading.timestamp).in_(timestamps),
            col(ProcessedReading.chunk_id) == chunk.chunk_id,
        )
        .values(delivered_to_c2=True)
    )

    with SessionLocal.begin() as session:
        session.execute(statement)
