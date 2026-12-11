"""Database tests for the C1 tables and the F5 persistence path.

All tests run against in-memory SQLite (fixtures in test/conftest.py), so no
PostgreSQL server is needed. Each test gets a fresh, empty database.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlmodel import SQLModel, col

from validation_service_c1.api import app
from validation_service_c1.c2_schema import DataDrift, DriftChunk, Reading
from validation_service_c1.db.database_schema import ProcessedReading, SensorReading
from validation_service_c1.db.save_processed_readings import (
    mark_readings_as_delivered,
    save_processed_readings,
)

TIMESTAMP = datetime(2014, 1, 14, 10, 0)
FLAGS = [{"sensor": "temperature", "issue": "missing_value", "action": "imputed", "original_value": None}]


def make_processed(hour=10, model_version="test-v1", **overrides) -> ProcessedReading:
    fields: dict[str, Any] = {
        "machine_id": "M001",
        "timestamp": datetime(2014, 1, 14, hour, 0),
        "operating_mode": "NORMAL",
        "temperature": 75.0,
        "vibration": 2.5,
        "pressure": 100.0,
        "rpm": 1500.0,
        "power": 50.0,
        "unusual_operating_condition": None,
        "quality_flags": FLAGS,
        "chunk_id": "M001-2014-01-14T10:00:00Z",
        "model_version": model_version,
        "delivered_to_c2": False,
    }
    fields.update(overrides)
    return ProcessedReading(**fields)


def stored_readings(session) -> list[ProcessedReading]:
    return list(session.scalars(select(ProcessedReading).order_by(col(ProcessedReading.timestamp))))


# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------
def test_database_tables_exist(sqlite_engine):
    tables = inspect(sqlite_engine).get_table_names()
    assert "sensor_readings" in tables
    assert "processed_readings" in tables


def test_insert_and_read_sensor_reading(db_session):
    """An original sensor reading can be stored and read back by its key."""
    reading = SensorReading(
        machine_id="M001",
        timestamp=TIMESTAMP,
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
    db_session.add(reading)
    db_session.flush()
    db_session.expunge_all()  # read from the database, not the ORM cache

    result = db_session.get(SensorReading, {"machine_id": "M001", "timestamp": TIMESTAMP})

    assert result is not None
    assert result.timestamp == TIMESTAMP
    assert (result.temperature, result.vibration, result.pressure) == (75.0, 2.5, 100.0)
    assert (result.rpm, result.power) == (1500.0, 50.0)
    assert result.anomaly is False
    assert result.anomaly_type is None
    assert result.concept_drift_active is False


def test_insert_and_read_processed_reading(db_session):
    """A processed reading keeps its quality flags (JSON) and gets the server defaults."""
    db_session.add(make_processed())
    db_session.flush()
    db_session.expunge_all()

    result = db_session.get(
        ProcessedReading, {"machine_id": "M001", "timestamp": TIMESTAMP, "model_version": "test-v1"}
    )

    assert result is not None
    assert result.unusual_operating_condition is None
    assert result.quality_flags == FLAGS
    assert result.chunk_id == "M001-2014-01-14T10:00:00Z"
    assert result.delivered_to_c2 is False
    assert result.processed_at is not None


# --------------------------------------------------------------------------
# save_processed_readings / mark_readings_as_delivered
# --------------------------------------------------------------------------
def test_save_processed_readings_stores_every_row(sqlite_db, db_session):
    save_processed_readings([make_processed(10), make_processed(11)])
    assert [r.timestamp.hour for r in stored_readings(db_session)] == [10, 11]


def test_save_processed_readings_ignores_duplicates(sqlite_db, db_session):
    """Same machine, timestamp and model version: the first row wins, nothing raises."""
    save_processed_readings([make_processed(10, temperature=75.0)])
    save_processed_readings([make_processed(10, temperature=99.0), make_processed(11)])

    rows = stored_readings(db_session)
    assert [(r.timestamp.hour, r.temperature) for r in rows] == [(10, 75.0), (11, 75.0)]


def test_same_reading_with_another_model_version_is_a_new_row(sqlite_db, db_session):
    save_processed_readings([make_processed(10, "v1"), make_processed(10, "v2")])
    assert sorted(r.model_version for r in stored_readings(db_session)) == ["v1", "v2"]


def test_save_processed_readings_with_no_rows_does_nothing(sqlite_db, db_session):
    save_processed_readings([])
    assert stored_readings(db_session) == []


def test_mark_readings_as_delivered_only_touches_the_chunk(sqlite_db, db_session):
    save_processed_readings(
        [
            make_processed(10),
            make_processed(11, chunk_id="M001-2014-01-14T11:00:00Z"),  # another chunk
        ]
    )
    chunk = DriftChunk(
        schema_version="1.0",
        chunk_id="M001-2014-01-14T10:00:00Z",
        machine_id="M001",
        model_version="test-v1",
        data_drift=DataDrift(detected=False),
        readings=[
            Reading(
                timestamp=datetime(2014, 1, 14, 10, 0, tzinfo=UTC),
                operating_mode="NORMAL",
                temperature=75.0,
                vibration=2.5,
                pressure=100.0,
                rpm=1500.0,
                power=50.0,
                unusual_operating_condition=False,
            )
        ],
    )

    mark_readings_as_delivered(chunk)

    assert [(r.timestamp.hour, r.delivered_to_c2) for r in stored_readings(db_session)] == [(10, True), (11, False)]


# --------------------------------------------------------------------------
# POST /v1/chunks persists to the database (F5)
# --------------------------------------------------------------------------
def make_record(hour, machine_id="M001", **overrides):
    record = {
        "timestamp": f"2014-01-14T{hour:02d}:00:00",
        "machine_id": machine_id,
        "operating_mode": "NORMAL",
        "temperature": 70.0 + hour,
        "vibration": 0.3 + hour / 100,
        "pressure": 5.0 + hour,
        "rpm": 1500.0 + hour,
        "power": 12.0 + hour,
    }
    record.update(overrides)
    return record


@pytest.fixture
def no_forwarder(monkeypatch):
    monkeypatch.setattr(app.state, "forwarder", None, raising=False)


def test_accepted_chunk_is_stored(sqlite_db, db_session, no_forwarder):
    records = [make_record(0), make_record(1, temperature=None), make_record(2)]
    response = TestClient(app).post("/v1/chunks", json={"records": records})
    assert response.status_code == 200

    rows = stored_readings(db_session)
    assert len(rows) == 3
    assert {r.chunk_id for r in rows} == {"M001-2014-01-14T00:00:00Z"}
    imputed = rows[1]
    assert imputed.temperature == pytest.approx(71.0)  # median of 70 and 72
    assert imputed.quality_flags == [
        {"sensor": "temperature", "issue": "missing_value", "action": "imputed", "original_value": None}
    ]
    assert imputed.unusual_operating_condition is None
    assert all(r.delivered_to_c2 is False for r in rows)


def test_posting_the_same_chunk_twice_stores_it_once(sqlite_db, db_session, no_forwarder):
    client = TestClient(app)
    for _ in range(2):
        assert client.post("/v1/chunks", json={"records": [make_record(0)]}).status_code == 200
    assert len(stored_readings(db_session)) == 1


def test_invalid_chunk_stores_nothing(sqlite_db, db_session, no_forwarder):
    response = TestClient(app).post("/v1/chunks", json={"records": [make_record(0, machine_id="")]})
    assert response.status_code == 422
    assert stored_readings(db_session) == []


def test_database_failure_returns_503(sqlite_db, sqlite_engine, no_forwarder):
    """A broken database (here: the table is gone) gives 503, not a crash."""
    SQLModel.metadata.tables["processed_readings"].drop(sqlite_engine)
    response = TestClient(app).post("/v1/chunks", json={"records": [make_record(0)]})
    assert response.status_code == 503
    assert response.json()["detail"]["stage"] == "database persistence (F5)"
