import os
from datetime import datetime

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session


from validation_service_c1.db.database_schema import Base
from sqlalchemy import inspect
from datetime import datetime
from fastapi.testclient import TestClient

from validation_service_c1 import chunk_service
from validation_service_c1.api import app
from validation_service_c1.db.database_schema import SensorReading
from datetime import datetime

from validation_service_c1.db.database_schema import ProcessedReading

from validation_service_c1.db.database_schema import (
    Base,
    ProcessedReading,
    SensorReading,
)


# Database fixtures for integration tests.
# These fixtures set up a test database and provide a session for each test,
# ensuring that changes made during tests do not persist and affect other tests.


@pytest.fixture(scope="module")
def test_engine():
    """Create the database engine and initialise the test tables.

    Yields:
        SQLAlchemy engine connected to the test database.
    """
    engine = create_engine(
        os.environ["TEST_DATABASE_URL"],
        pool_pre_ping=True,
    )

    if engine.url.database != "validation_c1_test":
        engine.dispose()
        raise RuntimeError("Tests must use validation_c1_test.")

    try:
        Base.metadata.create_all(bind=engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(test_engine):
    """Provide an isolated database session for each test.

    Rolls back changes after each test to prevent test data
    from affecting subsequent tests.

    Args:
        test_engine: SQLAlchemy test database engine.

    Yields:
        SQLAlchemy database session.
    """
    with test_engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)

        try:
            yield session
        finally:
            session.close()
            transaction.rollback()


# Test to verify that both tables exist is database


def test_database_tables_exist(test_engine):
    """Verify that both required database tables exist."""
    inspector = inspect(test_engine)
    tables = inspector.get_table_names()

    assert "sensor_readings" in tables
    assert "processed_readings" in tables


# Test writing and reading sensor_readings
def test_insert_and_read_sensor_reading(db_session):
    """Verify that an original sensor reading can be stored and retrieved."""

    timestamp = datetime(2014, 1, 14, 10, 0)

    reading = SensorReading(
        machine_id="M001",
        timestamp=timestamp,
        operating_mode="NORMAL",
        temperature=75.0,
        vibration=2.5,
        pressure=100.0,
        rpm=1500.0,
        power=50.0,
        anomaly=False,
        anomaly_type=None,
        failure_probability_gt=0.01,
        failure_in_7_days=False,
        remaining_useful_life_hours=1000,
        failure_type="none",
        important_features="temperature",
        maintenance_action="none",
        priority="low",
        concept_drift_active=False,
    )

    # Insert the reading into PostgreSQL.
    db_session.add(reading)
    db_session.flush()

    # Remove cached ORM objects to ensure retrieval from PostgreSQL.
    db_session.expunge_all()

    # Retrieve the reading using its composite primary key.
    result = db_session.get(
        SensorReading,
        {
            "machine_id": "M001",
            "timestamp": timestamp,
        },
    )

    # Verify the retrieved data.
    assert result is not None
    assert result.machine_id == "M001"
    assert result.timestamp == timestamp
    assert result.operating_mode == "NORMAL"
    assert result.temperature == 75.0
    assert result.vibration == 2.5
    assert result.pressure == 100.0
    assert result.rpm == 1500.0
    assert result.power == 50.0
    assert result.anomaly is False
    assert result.anomaly_type is None
    assert result.concept_drift_active is False


def test_insert_and_read_processed_reading(db_session):
    """Verify that processed sensor readings and quality flags
    can be stored and retrieved from PostgreSQL.
    """
    timestamp = datetime(2014, 1, 14, 10, 0)

    quality_flags = [
        {
            "sensor": "temperature",
            "issue": "missing_value",
            "action": "imputed",
            "original_value": None,
        }
    ]

    reading = ProcessedReading(
        machine_id="M001",
        timestamp=timestamp,
        operating_mode="NORMAL",
        temperature=75.0,
        vibration=2.5,
        pressure=100.0,
        rpm=1500.0,
        power=50.0,
        unusual_operating_condition=None,
        quality_flags=quality_flags,
        chunk_id="M001-2014-01-14T10:00:00Z",
        model_version="test-v1",
        delivered_to_c2=False,
    )

    # Insert the processed reading.
    db_session.add(reading)
    db_session.flush()

    # Remove cached ORM objects.
    db_session.expunge_all()

    # Retrieve the reading from PostgreSQL.
    result = db_session.get(
        ProcessedReading,
        {
            "machine_id": "M001",
            "timestamp": timestamp,
            "model_version": "test-v1",
        },
    )

    # Verify the stored data.
    assert result is not None
    assert result.machine_id == "M001"
    assert result.timestamp == timestamp
    assert result.operating_mode == "NORMAL"
    assert result.temperature == 75.0
    assert result.vibration == 2.5
    assert result.pressure == 100.0
    assert result.rpm == 1500.0
    assert result.power == 50.0
    assert result.unusual_operating_condition is None
    assert result.quality_flags == quality_flags
    assert result.chunk_id == "M001-2014-01-14T10:00:00Z"
    assert result.model_version == "test-v1"
    assert result.delivered_to_c2 is False
    assert result.processed_at is not None


# prevent the existing F1 API tests from connecting to PostgreSQL,
# while allowing them to continue testing validation and imputation as before.
# Automatically execute this fixture before every api test in api.


@pytest.fixture(autouse=True)
def mock_database_persistence(monkeypatch):
    """Mock database persistence for F1 API tests.

    Prevents API tests from writing to PostgreSQL, allowing
    validation and imputation to be tested independently.

    Args:
        monkeypatch: Pytest fixture used to replace database persistence.
    """
    monkeypatch.setattr(
        chunk_service,
        "save_processed_readings",
        lambda readings: None,
    )
