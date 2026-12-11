"""Tests for sending accepted chunks to C2 from POST /v1/chunks.

Covers chunk_service.send_to_c2 (with a fake forwarder) and the api.py lifespan
(with a real forwarder whose HTTP client talks to httpx.MockTransport).
"""

import logging
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from validation_service_c1 import api, chunk_service
from validation_service_c1.api import app
from validation_service_c1.c2_schema import DriftChunk
from validation_service_c1.db.database_schema import ProcessedReading

# Every request in this module stores its readings in in-memory SQLite.
pytestmark = pytest.mark.usefixtures("sqlite_db")


def make_record(hour=0, machine_id="M001", **overrides):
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


class FakeForwarder:
    """Records what the route submits instead of sending it."""

    def __init__(self):
        self.submitted: list[DriftChunk] = []

    def submit(self, chunk: DriftChunk) -> None:
        self.submitted.append(chunk)


@pytest.fixture
def fake_forwarder(monkeypatch):
    forwarder = FakeForwarder()
    # raising=False: the attribute only exists while the lifespan runs.
    monkeypatch.setattr(app.state, "forwarder", forwarder, raising=False)
    return forwarder


# --------------------------------------------------------------------------
# send_to_c2
# --------------------------------------------------------------------------
def test_accepted_chunk_is_submitted_once_per_machine(fake_forwarder):
    records = [make_record(0, "M001"), make_record(1, "M001"), make_record(0, "M002")]
    response = TestClient(app).post("/v1/chunks", json={"records": records})

    assert response.status_code == 200
    assert [c.machine_id for c in fake_forwarder.submitted] == ["M001", "M002"]
    assert [len(c.readings) for c in fake_forwarder.submitted] == [2, 1]


def test_imputed_value_reaches_c2_with_its_flag(fake_forwarder):
    records = [make_record(0), make_record(1, power=None), make_record(2)]
    TestClient(app).post("/v1/chunks", json={"records": records})

    (chunk,) = fake_forwarder.submitted
    assert chunk.readings[1].power == pytest.approx(13.0)
    assert [f.sensor for f in chunk.readings[1].quality_flags] == ["power"]


def test_response_body_is_unchanged_by_forwarding(fake_forwarder):
    records = [make_record(0), make_record(1)]
    with_forwarding = TestClient(app).post("/v1/chunks", json={"records": records}).json()
    app.state.forwarder = None
    without_forwarding = TestClient(app).post("/v1/chunks", json={"records": records}).json()

    assert with_forwarding == without_forwarding


def test_payload_build_failure_still_returns_200_and_is_logged(fake_forwarder, monkeypatch, caplog):
    def broken(imputed):
        raise RuntimeError("builder exploded")

    monkeypatch.setattr(chunk_service, "build_c2_requests", broken)
    with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
        response = TestClient(app).post("/v1/chunks", json={"records": [make_record(0)]})

    assert response.status_code == 200
    assert fake_forwarder.submitted == []
    assert "payload build" in caplog.text


def test_invalid_chunk_is_never_submitted(fake_forwarder):
    response = TestClient(app).post("/v1/chunks", json={"records": [make_record(0, machine_id="")]})

    assert response.status_code == 422
    assert fake_forwarder.submitted == []


def test_without_a_forwarder_the_chunk_is_still_accepted(monkeypatch):
    monkeypatch.setattr(app.state, "forwarder", None, raising=False)
    response = TestClient(app).post("/v1/chunks", json={"records": [make_record(0)]})
    assert response.status_code == 200


# --------------------------------------------------------------------------
# Lifespan: real forwarder, mock C2
# --------------------------------------------------------------------------
@pytest.fixture
def mock_c2(monkeypatch):
    """Point the lifespan's AsyncClient at a MockTransport and record requests."""
    received: list[httpx.Request] = []
    lock = threading.Lock()

    def handler(request: httpx.Request) -> httpx.Response:
        with lock:
            received.append(request)
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        api.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs)
    )
    # Restore app.state afterwards so other test files see no forwarder.
    monkeypatch.setattr(app.state, "forwarder", None, raising=False)
    monkeypatch.setattr(app.state, "http_client", None, raising=False)
    return received


def wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)


def test_lifespan_starts_a_forwarder_that_posts_to_c2(mock_c2, monkeypatch):
    monkeypatch.setenv("C2_URL", "http://c2.test")
    records = [make_record(0, "M001"), make_record(0, "M002")]

    with TestClient(app) as client:
        assert app.state.forwarder is not None
        response = client.post("/v1/chunks", json={"records": records})
        assert response.status_code == 200
        wait_for(lambda: len(mock_c2) == 2)

    assert {str(r.url) for r in mock_c2} == {"http://c2.test/api/v1/data"}
    assert sorted(r.headers["X-Chunk-Id"] for r in mock_c2) == [
        "M001-2014-01-14T00:00:00Z",
        "M002-2014-01-14T00:00:00Z",
    ]


def test_delivered_readings_are_marked_in_the_database(mock_c2, monkeypatch, db_session):
    monkeypatch.setenv("C2_URL", "http://c2.test")

    def delivered_flags():
        db_session.expire_all()
        return [r.delivered_to_c2 for r in db_session.scalars(select(ProcessedReading))]

    with TestClient(app) as client:
        assert client.post("/v1/chunks", json={"records": [make_record(0), make_record(1)]}).status_code == 200
        wait_for(lambda: delivered_flags() == [True, True])


@pytest.mark.parametrize("c2_url", [None, "", "   "])
def test_unset_or_empty_c2_url_disables_forwarding(mock_c2, monkeypatch, caplog, c2_url):
    if c2_url is None:
        monkeypatch.delenv("C2_URL", raising=False)
    else:
        monkeypatch.setenv("C2_URL", c2_url)

    with caplog.at_level(logging.INFO, logger="uvicorn.error"), TestClient(app) as client:
        assert app.state.forwarder is None
        response = client.post("/v1/chunks", json={"records": [make_record(0)]})

    assert response.status_code == 200
    assert mock_c2 == []
    assert "forwarding to C2 is disabled" in caplog.text
