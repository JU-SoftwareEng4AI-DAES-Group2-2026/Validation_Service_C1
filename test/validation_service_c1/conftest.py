"""Shared fixtures for C1 tests."""

import pytest


from validation_service_c1 import chunk_service, c2_forwarder


@pytest.fixture
def mock_database_persistence(monkeypatch):
    """Mock database persistence for API-level tests.

    Prevents tests from writing to PostgreSQL, allowing
    application functionality to be tested independently.

    Args:
        monkeypatch: Pytest fixture used to replace database persistence.
    """
    monkeypatch.setattr(
        chunk_service,
        "save_processed_readings",
        lambda readings: None,
    )


@pytest.fixture
def mock_database_delivery_status():
    """Mock database delivery status updates for C2 forwarder tests.

    Prevents forwarder tests from updating PostgreSQL after
    successfully delivering chunks to C2.
    """
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            c2_forwarder,
            "mark_readings_as_delivered",
            lambda chunk: None,
        )
        yield
