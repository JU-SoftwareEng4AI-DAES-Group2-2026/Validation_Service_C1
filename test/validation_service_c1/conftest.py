"""Shared fixtures for C1 tests."""

import pytest

from validation_service_c1 import chunk_service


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
