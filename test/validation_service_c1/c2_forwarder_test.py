"""Tests for the C2 forwarder core (DELV-02, DELV-03, DELV-04, OBS-01, TEST-02).

Every test uses injected time (FakeTime: sleep, clock and rng) and
httpx2.MockTransport only: no blocking sleeps, no sockets and no real C2. Each
test builds its own requests through the real path (SensorBatch ->
service.process_chunk -> build_c2_requests), so the tests share no mutable state
and pass in any order.
"""

import asyncio
import logging
import threading
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest

from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import build_c2_requests
from validation_service_c1.c2_forwarder import (
    C2Forwarder,
    ForwarderConfig,
    build_forwarder_from_env,
)
from validation_service_c1.schema import SensorBatch
from validation_service_c1.service import process_chunk

C2_URL = "http://c2.test/api/v1/data"


def make_record(timestamp, machine_id="M001", mode="NORMAL", **overrides):
    """Build one valid raw reading. Pass e.g. temperature=None to override a field."""
    record = {
        "timestamp": timestamp,
        "machine_id": machine_id,
        "operating_mode": mode,
        "temperature": 70.0,
        "vibration": 0.3,
        "pressure": 5.0,
        "rpm": 1500.0,
        "power": 12.0,
    }
    record.update(overrides)
    return record


def build(records):
    """Run records through ingest validation, imputation and the builder."""
    batch = SensorBatch.model_validate({"records": records})
    return build_c2_requests(process_chunk(batch).imputed)


def make_request(machine_id: str = "M001", hour: int = 10) -> MachineDataRequest:
    """Build one real request; distinct hours give distinct chunk_ids."""
    return build([make_record(f"2014-01-14T{hour:02d}:00:00", machine_id=machine_id)])[
        0
    ]


class FakeTime:
    """Injected sleep and clock: advance a fake now instead of waiting."""

    def __init__(self) -> None:
        self.now = 0.0
        self.delays: list[float] = []

    def clock(self) -> float:
        """Return the fake monotonic time."""
        return self.now

    async def sleep(self, delay: float) -> None:
        """Record the delay, advance the fake clock and yield like a real sleep."""
        self.delays.append(delay)
        self.now += delay
        # Yield to the loop so stop() callbacks are not starved by the worker.
        await asyncio.sleep(0)


class RecordingTransport(httpx2.MockTransport):
    """A MockTransport that remembers whether the client closed it."""

    def __init__(self, handler: Callable) -> None:
        super().__init__(handler)
        self.closed = False

    async def aclose(self) -> None:
        """Remember the close, then close like the parent."""
        self.closed = True
        await super().aclose()


def outcome_records(caplog: pytest.LogCaptureFixture) -> list[Any]:
    """Return the log records that carry an outcome attribute (OBS-01).

    Typed Any because the outcome fields are set through logging's ``extra``.
    """
    return [record for record in caplog.records if hasattr(record, "outcome")]


def forwarder_threads() -> list[threading.Thread]:
    """Return the live forwarder threads."""
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == "c2-forwarder" and thread.is_alive()
    ]


@pytest.fixture
def forwarders() -> Iterator[Callable[..., C2Forwarder]]:
    """Yield a factory for forwarders and stop every one made, even on failure."""
    made: list[C2Forwarder] = []

    def make(
        handler: Callable,
        config: ForwarderConfig | None = None,
        fake: FakeTime | None = None,
        rng: float = 1.0,
    ) -> C2Forwarder:
        fake = fake or FakeTime()
        forwarder = C2Forwarder(
            config or ForwarderConfig(url=C2_URL),
            transport=RecordingTransport(handler),
            sleep=fake.sleep,
            clock=fake.clock,
            rng=lambda: rng,
        )
        made.append(forwarder)
        return forwarder

    yield make
    # stop() is idempotent; this prevents leaked daemon threads after a failure.
    for forwarder in made:
        forwarder.stop()


def test_submitted_request_is_posted_to_c2_and_logged_as_delivered(caplog):
    """CONF-01, DELV-02, OBS-01, D-04: one JSON POST, one delivered line, clean stop."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001")
    seen: list[httpx2.Request] = []

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        seen.append(http_request)
        return httpx2.Response(200, json={"status": "ok"})

    transport = RecordingTransport(handler)
    fake = FakeTime()
    assert build_forwarder_from_env({}) is None
    forwarder = build_forwarder_from_env(
        {"C2_URL": "http://c2.test/"},
        transport=transport,
        sleep=fake.sleep,
        clock=fake.clock,
        rng=lambda: 1.0,
    )
    assert forwarder is not None
    assert forwarder.config.url == C2_URL
    try:
        forwarder.start()
        assert forwarder.submit(request) is True
        assert forwarder.wait_idle(5) is True
    finally:
        forwarder.stop()

    assert len(seen) == 1
    sent = seen[0]
    assert sent.method == "POST"
    assert str(sent.url) == C2_URL
    assert sent.headers["content-type"] == "application/json"
    assert sent.headers["x-chunk-id"] == request.chunk_id
    assert sent.content == request.to_wire_json().encode()
    assert sent.extensions["timeout"] == {
        "connect": 3.0,
        "read": 10.0,
        "write": 5.0,
        "pool": 5.0,
    }

    (record,) = outcome_records(caplog)
    assert record.name == "uvicorn.error"
    assert record.levelno == logging.INFO
    assert record.outcome == "delivered"
    assert record.chunk_id == request.chunk_id
    assert record.machine_id == "M001"
    assert record.attempts == 1
    assert record.status == 200
    counters = forwarder.counters()
    assert counters["submitted"] == 1
    assert counters["delivered"] == 1
    assert transport.closed is True
    assert forwarder_threads() == []


def test_request_mutated_after_build_is_dropped_before_sending(forwarders, caplog):
    """DELV-02, OBS-01, D-03, WR-01: a request changed after build is never sent."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    calls: list[httpx2.Request] = []

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        calls.append(http_request)
        return httpx2.Response(200)

    request = make_request("M001")
    # The model is frozen only shallowly, so the list can still be changed; a
    # duplicate timestamp breaks the contract that to_wire_json re-checks.
    request.readings.append(request.readings[0])
    forwarder = forwarders(handler)
    forwarder.start()
    assert forwarder.submit(request) is False
    forwarder.stop()

    assert calls == []
    (record,) = outcome_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.outcome == "dropped"
    assert record.reason == "invalid_request"
    assert record.chunk_id == request.chunk_id
    counters = forwarder.counters()
    assert counters["submitted"] == 1
    assert counters["dropped"] == 1
