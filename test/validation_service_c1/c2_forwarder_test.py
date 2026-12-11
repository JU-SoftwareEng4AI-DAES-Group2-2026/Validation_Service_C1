"""Tests for the background C2 sender (c2_forwarder.py).

C2 is replaced by httpx.MockTransport, so no network is used. Backoff is set to
0 so retries run immediately. Each test drives its own event loop with
asyncio.run, and submit() is called from a worker thread the way a sync FastAPI
route calls it.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from validation_service_c1.c2_forwarder import C2Forwarder
from validation_service_c1.c2_schema import DataDrift, DriftChunk, Reading

# A delivered chunk is marked in the database; that update goes to in-memory SQLite.
pytestmark = pytest.mark.usefixtures("sqlite_db")

BASE_URL = "http://c2.test"
ENDPOINT = f"{BASE_URL}/api/v1/data"
# Kept so wait_until still sleeps for real when a test patches asyncio.sleep.
_real_sleep = asyncio.sleep


def make_chunk(machine_id="M006", hour=14):
    timestamp = datetime(2013, 9, 2, hour, tzinfo=UTC)
    reading = Reading(
        timestamp=timestamp,
        operating_mode="NORMAL",
        temperature=55.8,
        vibration=4.71,
        pressure=96.4,
        rpm=1652.3,
        power=224.1,
        unusual_operating_condition=False,
    )
    return DriftChunk(
        schema_version="1.0",
        chunk_id=f"{machine_id}-2013-09-02T{hour:02d}:00:00Z",
        machine_id=machine_id,
        model_version="c1-unusual-condition",
        data_drift=DataDrift(detected=False),
        readings=[reading],
    )


async def wait_until(condition: Callable[[], bool], timeout: float = 2.0) -> None:
    """Yield to the worker until condition() holds, or fail after timeout."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await _real_sleep(0.005)


def make_forwarder(
    handler,
    queue_size: int = 1000,
    max_attempts: int = 5,
    backoff_base_s: float = 0.0,
    backoff_cap_s: float = 0.0,
) -> tuple[C2Forwarder, httpx.AsyncClient]:
    """A forwarder whose client talks to a MockTransport; no backoff by default."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    forwarder = C2Forwarder(
        client,
        BASE_URL,
        queue_size=queue_size,
        max_attempts=max_attempts,
        backoff_base_s=backoff_base_s,
        backoff_cap_s=backoff_cap_s,
    )
    return forwarder, client


def messages(caplog, text: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


@pytest.fixture(autouse=True)
def capture_forwarder_logs(caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")


# --------------------------------------------------------------------------
# Delivery
# --------------------------------------------------------------------------
def test_chunk_is_posted_with_body_and_headers(caplog):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    chunk = make_chunk()

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, chunk)
            await wait_until(lambda: bool(messages(caplog, "C2 delivered")))
            await forwarder.stop()

    asyncio.run(scenario())

    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == ENDPOINT
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["X-Chunk-Id"] == chunk.chunk_id
    assert json.loads(request.content) == json.loads(chunk.model_dump_json())
    assert messages(caplog, "C2 delivered") == [f"C2 delivered chunk_id={chunk.chunk_id} attempts=1 status=200"]


def test_trailing_slash_in_base_url_is_ignored():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200)

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        forwarder = C2Forwarder(client, BASE_URL + "/")
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(seen))
            await forwarder.stop()

    asyncio.run(scenario())
    assert seen == [ENDPOINT]


def test_chunks_are_sent_in_submission_order():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["X-Chunk-Id"])
        return httpx.Response(200)

    chunks = [make_chunk("M006", 14), make_chunk("M007", 14), make_chunk("M006", 15)]

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            for chunk in chunks:
                await asyncio.to_thread(forwarder.submit, chunk)
            await wait_until(lambda: len(seen) == 3)
            await forwarder.stop()

    asyncio.run(scenario())
    assert seen == [c.chunk_id for c in chunks]


# --------------------------------------------------------------------------
# Retries and rejection
# --------------------------------------------------------------------------
@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_retryable_status_is_retried_until_success(caplog, status):
    answers = iter([httpx.Response(status), httpx.Response(status), httpx.Response(201)])

    async def scenario():
        forwarder, client = make_forwarder(lambda request: next(answers))
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(messages(caplog, "C2 delivered")))
            await forwarder.stop()

    asyncio.run(scenario())
    (delivered,) = messages(caplog, "C2 delivered")
    assert "attempts=3 status=201" in delivered


def test_connection_error_is_retried(caplog):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200)

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(messages(caplog, "C2 delivered")))
            await forwarder.stop()

    asyncio.run(scenario())
    assert calls == 2
    assert "attempts=2" in messages(caplog, "C2 delivered")[0]


@pytest.mark.parametrize("status", [301, 400, 404, 422])
def test_other_status_is_rejected_after_one_attempt(caplog, status):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(messages(caplog, "C2 rejected")))
            await forwarder.stop()

    asyncio.run(scenario())
    assert calls == 1
    (rejected,) = messages(caplog, "C2 rejected")
    assert f"attempts=1 status={status}" in rejected
    assert all(r.levelno == logging.ERROR for r in caplog.records if "C2 rejected" in r.getMessage())


def test_rejection_log_never_contains_the_echoed_readings(caplog):
    """C2 may echo the request back in a 422 body; it must not reach the log."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": [{"input": json.loads(request.content)}]})

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(messages(caplog, "C2 rejected")))
            await forwarder.stop()

    asyncio.run(scenario())
    assert "1652.3" not in caplog.text  # rpm value of the reading
    assert "55.8" not in caplog.text  # temperature value


def test_gives_up_after_max_attempts(caplog):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    async def scenario():
        forwarder, client = make_forwarder(handler, max_attempts=3)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: bool(messages(caplog, "C2 gave_up")))
            await forwarder.stop()

    asyncio.run(scenario())
    assert calls == 3
    assert "attempts=3 last_status=503" in messages(caplog, "C2 gave_up")[0]


def test_backoff_waits_between_attempts(monkeypatch):
    """Delays double from the base, are capped, and keep jitter in [0.5, 1]."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)
        await _real_sleep(0)

    monkeypatch.setattr("validation_service_c1.c2_forwarder.random.uniform", lambda a, b: 1.0)

    async def scenario():
        forwarder, client = make_forwarder(
            lambda request: httpx.Response(503), max_attempts=5, backoff_base_s=1.0, backoff_cap_s=3.0
        )
        monkeypatch.setattr("validation_service_c1.c2_forwarder.asyncio.sleep", fake_sleep)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, make_chunk())
            await wait_until(lambda: len(delays) >= 4)
            monkeypatch.undo()
            await forwarder.stop()

    asyncio.run(scenario())
    assert delays[:4] == [1.0, 2.0, 3.0, 3.0]


def test_unexpected_error_gives_up_one_chunk_and_the_worker_keeps_running(caplog):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("bug in the transport")
        return httpx.Response(200)

    first, second = make_chunk("M006"), make_chunk("M007")

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, first)
            await asyncio.to_thread(forwarder.submit, second)
            await wait_until(lambda: bool(messages(caplog, "C2 delivered")))
            await forwarder.stop()

    asyncio.run(scenario())
    assert f"chunk_id={first.chunk_id} reason=internal_error" in messages(caplog, "C2 gave_up")[0]
    assert f"chunk_id={second.chunk_id}" in messages(caplog, "C2 delivered")[0]


# --------------------------------------------------------------------------
# Queue bound, lifecycle and shutdown
# --------------------------------------------------------------------------
def test_submit_before_start_raises():
    forwarder, _ = make_forwarder(lambda request: httpx.Response(200))
    tmp_chunk = make_chunk()
    with pytest.raises(RuntimeError, match="before start"):
        forwarder.submit(tmp_chunk)


def test_full_queue_drops_the_new_chunk_and_never_blocks(caplog):
    release = asyncio.Event()
    in_flight = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        in_flight.set()
        await release.wait()
        return httpx.Response(200)

    first, queued, dropped = make_chunk("M006"), make_chunk("M007"), make_chunk("M008")

    async def scenario():
        forwarder, client = make_forwarder(handler, queue_size=1)
        async with client:
            forwarder.start()
            await asyncio.to_thread(forwarder.submit, first)
            await in_flight.wait()  # first is out of the queue, held at C2
            await asyncio.to_thread(forwarder.submit, queued)  # fills the queue
            await asyncio.to_thread(forwarder.submit, dropped)  # no room
            await wait_until(lambda: bool(messages(caplog, "queue_full")))
            release.set()
            await wait_until(lambda: len(messages(caplog, "C2 delivered")) == 2)
            await forwarder.stop()

    asyncio.run(scenario())
    assert messages(caplog, "queue_full") == [f"C2 dropped chunk_id={dropped.chunk_id} reason=queue_full"]
    delivered = " ".join(messages(caplog, "C2 delivered"))
    assert first.chunk_id in delivered and queued.chunk_id in delivered


def test_stop_logs_in_flight_and_queued_chunks_once(caplog):
    in_flight = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        in_flight.set()
        await asyncio.Event().wait()  # C2 never answers
        return httpx.Response(200)

    chunks = [make_chunk("M006"), make_chunk("M007"), make_chunk("M008")]

    async def scenario():
        forwarder, client = make_forwarder(handler)
        async with client:
            forwarder.start()
            for chunk in chunks:
                await asyncio.to_thread(forwarder.submit, chunk)
            await in_flight.wait()
            await wait_until(lambda: forwarder._queue.qsize() == 2)
            await forwarder.stop()

    asyncio.run(scenario())
    dropped = messages(caplog, "reason=shutdown")
    assert sorted(dropped) == sorted(f"C2 dropped chunk_id={c.chunk_id} reason=shutdown" for c in chunks)


def test_stop_without_start_is_safe(caplog):
    async def scenario():
        forwarder, client = make_forwarder(lambda request: httpx.Response(200))
        async with client:
            await forwarder.stop()

    asyncio.run(scenario())
    assert not messages(caplog, "C2 dropped")
