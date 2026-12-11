"""Shared fixtures: every test that touches the database uses in-memory SQLite.

No PostgreSQL server is needed to run the tests, locally or in CI.
"""

import os
from collections.abc import Iterator

# database_connection.py builds its engine from DATABASE_URL at import time.
# Set it before any app module is imported, and overwrite any value from .env,
# so a test can never reach a real database.
os.environ["DATABASE_URL"] = "sqlite://"

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from validation_service_c1.db import database_connection, migrate, save_processed_readings


@pytest.fixture
def sqlite_engine() -> Iterator[Engine]:
    """A fresh in-memory SQLite database with all C1 tables, one per test.

    The tables come from the Alembic migrations, as in production, so every
    database test also runs them.

    StaticPool keeps a single connection, so the FastAPI threadpool, the C2
    forwarder's worker thread and the test all see the same in-memory database.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.begin() as connection:
        migrate.upgrade(connection=connection)
    yield engine
    engine.dispose()


@pytest.fixture
def sqlite_db(sqlite_engine, monkeypatch) -> Engine:
    """Point the service's database access at the in-memory SQLite engine.

    Patches the module-level engine and session factory, and the copy of
    SessionLocal that save_processed_readings imported by name.
    """
    session_factory = sessionmaker(bind=sqlite_engine)
    monkeypatch.setattr(database_connection, "engine", sqlite_engine)
    monkeypatch.setattr(database_connection, "SessionLocal", session_factory)
    monkeypatch.setattr(save_processed_readings, "SessionLocal", session_factory)
    return sqlite_engine


@pytest.fixture
def db_session(sqlite_engine) -> Iterator[Session]:
    """A session on the in-memory database for reading and writing rows directly."""
    with Session(sqlite_engine) as session:
        yield session
