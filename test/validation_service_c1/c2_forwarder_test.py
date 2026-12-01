"""Tests for the C2 forwarder core (DELV-02, DELV-03, DELV-04, OBS-01, TEST-02).

Every test uses injected time (FakeTime: sleep, clock and rng) and
httpx2.MockTransport only: no blocking sleeps, no sockets and no real C2. Each
test builds its own requests through the real path (SensorBatch ->
service.process_chunk -> build_c2_requests), so the tests share no mutable state
and pass in any order.
"""

import asyncio
import json
import logging
import threading
import traceback
import zlib
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest

from validation_service_c1 import c2_forwarder as forwarder_module
from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import build_c2_requests
from validation_service_c1.c2_forwarder import (
    COUNTER_KEYS,
    RESPONSE_BODY_MAX_BYTES,
    C2Forwarder,
    ForwarderConfig,
    _discard_body,
    backoff_delay,
    build_forwarder_from_env,
    classify,
    retry_after_seconds,
    shard_for,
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


class BlockingSleep:
    """Injected sleep that never finishes: the item stays inside its backoff wait."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.sleeping = threading.Event()

    def clock(self) -> float:
        """Return a clock that never moves."""
        return 0.0

    async def sleep(self, delay: float) -> None:
        """Record the delay, announce the sleep and wait until cancelled."""
        self.delays.append(delay)
        self.sleeping.set()
        await asyncio.Event().wait()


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
        fake: FakeTime | BlockingSleep | None = None,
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


class Script:
    """A MockTransport handler that answers from a list and records its calls.

    An answer is a status code, a (status, headers) tuple or an exception class
    raised as a transport fault. The last answer repeats once the list runs out.
    """

    def __init__(self, *answers, body: str = "") -> None:
        self.answers = list(answers)
        self.body = body
        self.calls: list[tuple[str, bytes]] = []

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append((request.headers["x-chunk-id"], request.content))
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, type):
            raise answer("injected fault", request=request)
        status, headers = answer if isinstance(answer, tuple) else (answer, {})
        return httpx2.Response(status, headers=headers, text=self.body)


def deliver(forwarder: C2Forwarder, *requests: MachineDataRequest) -> None:
    """Start the forwarder, submit the requests, wait until idle and stop it."""
    forwarder.start()
    for request in requests:
        assert forwarder.submit(request) is True
    assert forwarder.wait_idle(5) is True
    forwarder.stop()


@pytest.mark.parametrize("status", [200, 201, 202, 204])
def test_classify_maps_every_2xx_to_delivered(status):
    """DELV-02: every 2xx counts as delivered (A3)."""
    assert classify(status) == "delivered"


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504, 599])
def test_classify_maps_408_429_and_5xx_to_retry(status):
    """DELV-03: 408, 429 and every status from 500 up are retried."""
    assert classify(status) == "retry"


@pytest.mark.parametrize("status", [100, 301, 302, 307, 308, 400, 401, 404, 409, 422])
def test_classify_maps_1xx_3xx_and_other_4xx_to_rejected(status):
    """DELV-04: 1xx, 3xx and every other 4xx are sent once and rejected."""
    assert classify(status) == "rejected"


def test_backoff_schedule_is_exact_with_injected_rng():
    """DELV-03: equal jitter, ceiling doubles from the base up to the cap."""
    top = [backoff_delay(n, 1.0, 30.0, 1.0) for n in range(1, 8)]
    low = [backoff_delay(n, 1.0, 30.0, 0.0) for n in range(1, 8)]
    assert top == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    assert low == [0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 15.0]


def test_backoff_delay_does_not_overflow_for_large_retry_numbers():
    """DELV-03: a huge retry number gives the capped value, not OverflowError."""
    assert backoff_delay(10_000, 1.0, 30.0, 1.0) == 30.0
    assert backoff_delay(10_000, 1.0, 30.0, 0.0) == 15.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("7", 7.0),
        (" 7 ", 7.0),
        ("120", 120.0),
        ("1.5", None),
        ("-1", None),
        ("abc", None),
        ("", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", None),
        (None, None),
    ],
)
def test_retry_after_seconds_accepts_only_plain_digits(value, expected):
    """DELV-03, A5: only a plain digit Retry-After is honoured."""
    assert retry_after_seconds(value) == expected


def test_transient_503s_are_retried_with_the_exact_schedule(forwarders, caplog):
    """DELV-03, TEST-02: 503, 503, 200 gives three attempts and delays 1 s, 2 s."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request()
    script = Script(503, 503, 200)
    fake = FakeTime()
    forwarder = forwarders(script, fake=fake)
    deliver(forwarder, request)

    assert fake.delays == [1.0, 2.0]
    assert forwarder.counters()["retries"] == 2
    (record,) = outcome_records(caplog)
    assert record.outcome == "delivered"
    assert record.attempts == 3
    assert record.status == 200


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.ConnectError,
        httpx2.ReadTimeout,
        httpx2.DecodingError,
        408,
        429,
        500,
        502,
        503,
        504,
    ],
)
def test_retryable_failures_are_retried_until_delivered(forwarders, caplog, failure):
    """DELV-03: each retryable failure is retried with identical body and chunk id."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request()
    script = Script(failure, 200)
    forwarder = forwarders(script)
    deliver(forwarder, request)

    (record,) = outcome_records(caplog)
    assert record.outcome == "delivered"
    assert record.attempts == 2
    assert len(script.calls) == 2
    assert set(script.calls) == {(request.chunk_id, request.to_wire_json().encode())}


@pytest.mark.parametrize("attempts", [1, 2, 10])
def test_max_attempts_bounds_the_number_of_http_attempts(forwarders, caplog, attempts):
    """DELV-03: an always-503 C2 receives exactly max_attempts POSTs."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    script = Script(503)
    fake = FakeTime()
    config = ForwarderConfig(url=C2_URL, max_attempts=attempts, max_total_s=10_000.0)
    forwarder = forwarders(script, config=config, fake=fake)
    deliver(forwarder, make_request())

    assert len(script.calls) == attempts
    assert len(fake.delays) == attempts - 1
    (record,) = outcome_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.outcome == "gave_up"
    assert record.reason == "max_attempts"
    assert record.attempts == attempts
    assert record.status == 503


@pytest.mark.parametrize(
    ("max_total_s", "delays", "attempts"),
    [(7.0, [1.0, 2.0], 3), (7.001, [1.0, 2.0, 4.0], 4)],
)
def test_max_total_time_stops_before_a_sleep_would_overshoot(
    forwarders, caplog, max_total_s, delays, attempts
):
    """DELV-03: a sleep that would end at the budget is not started."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    script = Script(503)
    fake = FakeTime()
    config = ForwarderConfig(url=C2_URL, max_attempts=100, max_total_s=max_total_s)
    forwarder = forwarders(script, config=config, fake=fake)
    deliver(forwarder, make_request())

    assert fake.delays == delays
    (record,) = outcome_records(caplog)
    assert record.outcome == "gave_up"
    assert record.reason == "max_total_time"
    assert record.attempts == attempts


@pytest.mark.parametrize(
    ("retry_after", "delays"),
    [("7", [7.0]), ("120", [30.0]), ("Wed, 21 Oct 2026 07:28:00 GMT", [1.0])],
)
def test_retry_after_raises_the_delay_but_never_above_the_cap(
    forwarders, retry_after, delays
):
    """DELV-03, A5: a digit Retry-After lifts the delay, capped at the backoff cap."""
    script = Script((503, {"Retry-After": retry_after}), 200)
    fake = FakeTime()
    forwarder = forwarders(script, fake=fake)
    deliver(forwarder, make_request())

    assert fake.delays == delays


def test_persistent_transport_error_gives_up_with_the_exception_name(
    forwarders, caplog
):
    """DELV-03: a dead C2 ends as gave_up with the exception class as status."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    script = Script(httpx2.ConnectError)
    config = ForwarderConfig(url=C2_URL, max_attempts=3, max_total_s=10_000.0)
    forwarder = forwarders(script, config=config)
    deliver(forwarder, make_request())

    (record,) = outcome_records(caplog)
    assert record.outcome == "gave_up"
    assert record.reason == "max_attempts"
    assert record.status == "ConnectError"
    assert record.attempts == 3


@pytest.mark.parametrize("status", [400, 401, 404, 409, 422, 301, 302, 307, 308])
def test_non_retryable_status_is_rejected_after_one_attempt(forwarders, caplog, status):
    """DELV-04: other 4xx and 3xx are sent once, never followed, logged at ERROR."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request()
    script = Script((status, {"Location": "http://evil.test/x"}))
    fake = FakeTime()
    forwarder = forwarders(script, fake=fake)
    deliver(forwarder, request)

    assert len(script.calls) == 1
    assert fake.delays == []
    assert forwarder.counters()["retries"] == 0
    assert forwarder.counters()["rejected_by_c2"] == 1
    (record,) = outcome_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.outcome == "rejected_by_c2"
    assert record.chunk_id == request.chunk_id
    assert record.status == status
    assert record.attempts == 1


def test_rejected_detail_describes_the_response_without_quoting_its_body(
    forwarders, caplog
):
    """DELV-04, T-02-05, T-02-14: only header metadata of C2's answer is logged."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    body = "bad\ninjected line" * 50
    script = Script(400, body=body)
    forwarder = forwarders(script)
    deliver(forwarder, make_request())

    (record,) = outcome_records(caplog)
    message = record.getMessage()
    assert "\n" not in message
    assert "injected line" not in message
    assert "bad" not in message
    assert "content_type='text/plain; charset=utf-8'" in message
    assert f"content_length='{len(body.encode())}'" in message
    assert len(message) < 400


def everything_logged(record: logging.LogRecord) -> str:
    """Join every part of a record that could carry text: message, args, extras."""
    parts = [record.getMessage(), str(record.args), record.exc_text or ""]
    standard = vars(logging.makeLogRecord({}))
    parts.extend(str(v) for k, v in vars(record).items() if k not in standard)
    if record.exc_info:
        parts.append("".join(traceback.format_exception(*record.exc_info)))
    return "\n".join(parts)


@pytest.mark.parametrize(
    ("status", "outcome"), [(422, "rejected_by_c2"), (503, "gave_up")]
)
def test_c2_answer_that_echoes_the_request_never_reaches_the_log(
    forwarders, caplog, status, outcome
):
    """CR-01, T-02-14: a 422/503 that echoes the readings leaves no reading in the log."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = build(
        [make_record("2014-01-14T10:00:00", temperature=71.3579, vibration=0.24681357)]
    )[0]
    echoed: list[str] = []

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        # Like FastAPI/Pydantic: "input" carries the request that failed.
        echoed.append(http_request.content.decode())
        return httpx2.Response(
            status,
            json={
                "detail": [
                    {
                        "type": "missing",
                        "loc": ["body", "readings"],
                        "msg": "Field required",
                        "input": json.loads(http_request.content),
                    }
                ]
            },
        )

    config = ForwarderConfig(url=C2_URL, max_attempts=2)
    forwarder = forwarders(handler, config=config)
    deliver(forwarder, request)

    assert "71.3579" in echoed[0]
    assert "0.24681357" in echoed[0]
    records = outcome_records(caplog)
    assert [r.outcome for r in records] == [outcome]
    assert caplog.records
    for log_record in caplog.records:
        text = everything_logged(log_record)
        for secret in ("71.3579", "0.24681357", "temperature", "Field required"):
            assert secret not in text


def test_unexpected_exception_gives_up_and_the_worker_keeps_running(forwarders, caplog):
    """DELV-04: a bug ends one item as gave_up internal_error; the next is served."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    first = make_request("M001", hour=10)
    second = make_request("M001", hour=11)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.headers["x-chunk-id"] == first.chunk_id:
            raise RuntimeError("bug in the transport")
        return httpx2.Response(200)

    forwarder = forwarders(handler)
    deliver(forwarder, first, second)

    by_chunk = {record.chunk_id: record for record in outcome_records(caplog)}
    assert by_chunk[first.chunk_id].outcome == "gave_up"
    assert by_chunk[first.chunk_id].reason == "internal_error"
    assert by_chunk[first.chunk_id].attempts == 1
    assert by_chunk[first.chunk_id].exc_info
    assert by_chunk[second.chunk_id].outcome == "delivered"


async def never_answers(http_request: httpx2.Request) -> httpx2.Response:
    """A C2 that accepts the request and never replies."""
    await asyncio.Event().wait()
    return httpx2.Response(200)


async def trickling_answer(http_request: httpx2.Request) -> httpx2.Response:
    """A C2 whose answer never ends: a byte arrives long before any read timeout."""

    async def body():
        while True:
            await asyncio.sleep(0.001)
            yield b"."

    return httpx2.Response(200, content=body())


def tight_config(**overrides: Any) -> ForwarderConfig:
    """Return a config whose per-attempt deadline is 0.04 s (four 0.01 s timeouts)."""
    return ForwarderConfig(
        url=C2_URL,
        connect_timeout_s=0.01,
        read_timeout_s=0.01,
        write_timeout_s=0.01,
        pool_timeout_s=0.01,
        **overrides,
    )


def test_attempt_without_an_answer_is_cut_off_and_retried(forwarders, caplog):
    """WR-01, T-02-12: one attempt has a hard deadline, then it is retried."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    config = tight_config(max_attempts=2, max_total_s=10_000.0)
    forwarder = forwarders(never_answers, config=config)
    deliver(forwarder, make_request())

    (record,) = outcome_records(caplog)
    assert record.outcome == "gave_up"
    assert record.reason == "max_attempts"
    assert record.attempts == 2
    assert record.status == "AttemptTimeout"
    assert forwarder.counters()["retries"] == 1


def test_endless_body_after_the_status_line_ends_the_attempt_with_that_status(
    forwarders, caplog
):
    """WR-01: a trickled body cannot hold the worker; the 2xx already received stands."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    config = tight_config()
    forwarder = forwarders(trickling_answer, config=config)
    deliver(forwarder, make_request())

    (record,) = outcome_records(caplog)
    assert record.outcome == "delivered"
    assert record.attempts == 1
    assert record.status == 200
    assert forwarder.counters()["retries"] == 0


def test_unused_response_body_is_read_only_up_to_the_cap():
    """WR-01: a huge answer is not held in memory; reading stops at the cap."""
    yielded: list[int] = []

    async def body():
        for _ in range(10_000):
            yielded.append(1)
            yield b"x" * 1024

    async def run() -> None:
        response = httpx2.Response(200, content=body())
        await _discard_body(response)
        await response.aclose()

    asyncio.run(run())

    assert len(yielded) == RESPONSE_BODY_MAX_BYTES // 1024


def wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Poll a condition with bounded Event waits (never a blocking sleep)."""
    pause = threading.Event()
    waited = 0.0
    while not predicate():
        if waited >= timeout:
            return False
        pause.wait(0.005)
        waited += 0.005
    return True


def test_shard_for_uses_the_machine_number_and_is_stable():
    """DELV-05: M<digits> maps by its number modulo workers, balanced for M001..M020."""
    machines = [f"M{n:03d}" for n in range(1, 21)]
    expected = [1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3, 0]
    assert [shard_for(machine, 4) for machine in machines] == expected
    for workers in range(1, 9):
        for machine in machines:
            shard = shard_for(machine, workers)
            assert shard in range(workers)
            assert shard == int(machine[1:]) % workers
            assert shard == shard_for(machine, workers)


def test_shard_for_falls_back_to_crc32_for_other_ids():
    """DELV-05: any other id uses zlib.crc32, never the salted built-in hash."""
    assert shard_for("X-1", 4) == 3
    for machine in ["X-1", "machine", "M01A"]:
        for workers in range(1, 9):
            assert shard_for(machine, workers) == zlib.crc32(machine.encode()) % workers


@pytest.mark.parametrize("workers", [1, 4, 32])
def test_same_machine_requests_are_delivered_in_submission_order(
    forwarders, caplog, workers
):
    """DELV-05, OBS-01: a retry of A never lets B or C overtake it."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    first, second, third = (make_request("M001", hour) for hour in (10, 11, 12))
    script = Script(503, 200)
    config = ForwarderConfig(url=C2_URL, workers=workers)
    forwarder = forwarders(script, config=config)
    deliver(forwarder, first, second, third)

    assert [chunk for chunk, _ in script.calls] == [
        first.chunk_id,
        first.chunk_id,
        second.chunk_id,
        third.chunk_id,
    ]
    assert [record.chunk_id for record in outcome_records(caplog)] == [
        first.chunk_id,
        second.chunk_id,
        third.chunk_id,
    ]


def test_single_worker_delivers_all_machines_in_global_submission_order(forwarders):
    """DELV-05: with one worker every machine shares shard 0 and order is global."""
    requests = [
        make_request("M001", 10),
        make_request("M002", 10),
        make_request("M001", 11),
    ]
    script = Script(200)
    forwarder = forwarders(script, config=ForwarderConfig(url=C2_URL, workers=1))
    deliver(forwarder, *requests)

    assert [chunk for chunk, _ in script.calls] == [r.chunk_id for r in requests]


def test_other_machines_are_delivered_while_one_machine_is_held(forwarders, caplog):
    """DELV-05: machines on different shards go out concurrently."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    held = make_request("M001", 10)
    other = make_request("M002", 10)
    gate = threading.Event()
    m002_answered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        if http_request.headers["x-chunk-id"] == held.chunk_id:
            await asyncio.to_thread(gate.wait, 5.0)
        else:
            m002_answered.set()
        return httpx2.Response(200)

    forwarder = forwarders(handler, config=ForwarderConfig(url=C2_URL, workers=4))
    forwarder.start()
    try:
        assert forwarder.submit(held) is True
        assert forwarder.submit(other) is True
        assert m002_answered.wait(5)
        # M002's outcome is logged while M001 is still held.
        assert wait_for(lambda: forwarder.counters()["delivered"] == 1)
        gate.set()
        assert forwarder.wait_idle(5) is True
    finally:
        gate.set()
        forwarder.stop()

    assert [record.chunk_id for record in outcome_records(caplog)] == [
        other.chunk_id,
        held.chunk_id,
    ]


def test_full_queue_drops_new_payloads_without_blocking(forwarders, caplog):
    """DELV-06, D-03, T-02-09, T-02-10: the bound holds globally and never blocks."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    requests = [make_request("M001", hour) for hour in range(10)]
    gate = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        await asyncio.to_thread(gate.wait, 5.0)
        return httpx2.Response(200)

    config = ForwarderConfig(url=C2_URL, queue_size=3)
    forwarder = forwarders(handler, config=config)
    forwarder.start()
    results: list[bool] = []

    def submit_all() -> None:
        results.extend(forwarder.submit(request) for request in requests)

    try:
        submitter = threading.Thread(target=submit_all)
        submitter.start()
        submitter.join(5)
        # C2 is still held, so a blocking submit would still be running here.
        assert not submitter.is_alive()
        assert results == [True] * 3 + [False] * 7
        dropped = [r for r in outcome_records(caplog) if r.outcome == "dropped"]
        assert len(dropped) == 7
        assert {r.reason for r in dropped} == {"queue_full"}
        assert {r.levelno for r in dropped} == {logging.ERROR}
        # Payloads already accepted are never evicted for the newer ones.
        assert {r.chunk_id for r in dropped} == {r.chunk_id for r in requests[3:]}
        gate.set()
        assert forwarder.wait_idle(5) is True
    finally:
        gate.set()
        forwarder.stop()

    delivered = [r for r in outcome_records(caplog) if r.outcome == "delivered"]
    assert [r.chunk_id for r in delivered] == [r.chunk_id for r in requests[:3]]
    counters = forwarder.counters()
    assert counters["submitted"] == 10
    assert counters["delivered"] == 3
    assert counters["dropped"] == 7


def test_queue_bound_counts_all_shards_together(forwarders, caplog):
    """DELV-06: queue_size is one global bound, not a per-worker bound."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    machines = ["M001", "M002", "M003", "M004"]
    requests = [make_request(machine, 10) for machine in machines]
    gate = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        await asyncio.to_thread(gate.wait, 5.0)
        return httpx2.Response(200)

    config = ForwarderConfig(url=C2_URL, queue_size=2, workers=4)
    forwarder = forwarders(handler, config=config)
    forwarder.start()
    try:
        results = [forwarder.submit(request) for request in requests]
        assert results == [True, True, False, False]
        gate.set()
        assert forwarder.wait_idle(5) is True
    finally:
        gate.set()
        forwarder.stop()

    assert forwarder.counters()["delivered"] == 2
    assert forwarder.counters()["dropped"] == 2


def test_submit_before_start_and_after_stop_is_dropped_not_raised(forwarders, caplog):
    """DELV-06, D-03: submit outside the running state returns False, never raises."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    script = Script(200)
    forwarder = forwarders(script)
    before = make_request("M001", 10)
    after = make_request("M001", 11)

    assert forwarder.submit(before) is False
    forwarder.start()
    forwarder.stop()
    assert forwarder.submit(after) is False

    assert script.calls == []
    records = outcome_records(caplog)
    assert [r.chunk_id for r in records] == [before.chunk_id, after.chunk_id]
    assert {r.outcome for r in records} == {"dropped"}
    assert {r.reason for r in records} == {"not_running"}
    assert {r.levelno for r in records} == {logging.ERROR}


def test_submit_of_a_non_request_is_dropped_not_raised(forwarders, caplog):
    """D-03, OBS-01: submit(None) returns False and logs one invalid_request drop."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    forwarder = forwarders(Script(200))
    forwarder.start()
    assert forwarder.submit(None) is False
    forwarder.stop()

    (record,) = outcome_records(caplog)
    assert record.outcome == "dropped"
    assert record.reason == "invalid_request"
    assert record.chunk_id == "-"
    assert record.levelno == logging.ERROR


def test_concurrent_submits_from_many_threads_each_send_their_own_body(forwarders):
    """DELV-02, D-03: eight threads released together each send their own bytes."""
    requests = [make_request(f"M{n:03d}", 10) for n in range(1, 9)]
    expected = {r.chunk_id: r.to_wire_json().encode() for r in requests}
    script = Script(200)
    forwarder = forwarders(script)
    forwarder.start()
    barrier = threading.Barrier(8)
    results: list[bool] = []

    def submit_one(request: MachineDataRequest) -> None:
        barrier.wait(5)
        results.append(forwarder.submit(request))

    threads = [threading.Thread(target=submit_one, args=(r,)) for r in requests]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert forwarder.wait_idle(5) is True
    forwarder.stop()

    assert results == [True] * 8
    assert len(script.calls) == 8
    assert dict(script.calls) == expected


def test_request_changed_after_submit_is_sent_as_submitted(forwarders):
    """DELV-02, WR-01: the bytes are captured at submit, later edits do not leak."""
    first = make_request("M001", 10)
    changed = make_request("M001", 11)
    captured = changed.to_wire_json().encode()
    gate = threading.Event()
    seen: dict[str, bytes] = {}

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        seen[http_request.headers["x-chunk-id"]] = http_request.content
        if http_request.headers["x-chunk-id"] == first.chunk_id:
            await asyncio.to_thread(gate.wait, 5.0)
        return httpx2.Response(200)

    forwarder = forwarders(handler, config=ForwarderConfig(url=C2_URL, workers=1))
    forwarder.start()
    try:
        assert forwarder.submit(first) is True
        assert forwarder.submit(changed) is True
        changed.readings.append(changed.readings[0])
        gate.set()
        assert forwarder.wait_idle(5) is True
    finally:
        gate.set()
        forwarder.stop()

    assert seen[changed.chunk_id] == captured


def test_same_request_submitted_twice_is_sent_twice(forwarders, caplog):
    """OBS-01: the forwarder never merges or de-duplicates on chunk_id."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001", 10)
    script = Script(200)
    forwarder = forwarders(script)
    deliver(forwarder, request, request)

    assert len(script.calls) == 2
    records = outcome_records(caplog)
    assert [r.outcome for r in records] == ["delivered", "delivered"]
    assert [r.chunk_id for r in records] == [request.chunk_id] * 2
    assert forwarder.counters()["delivered"] == 2


def build_with_transport(
    handler: Callable,
    config: ForwarderConfig,
    fake: FakeTime | BlockingSleep | None = None,
) -> tuple[C2Forwarder, RecordingTransport]:
    """Build a forwarder whose transport the test can inspect."""
    fake = fake or FakeTime()
    transport = RecordingTransport(handler)
    forwarder = C2Forwarder(
        config,
        transport=transport,
        sleep=fake.sleep,
        clock=fake.clock,
        rng=lambda: 1.0,
    )
    return forwarder, transport


def assert_counters_add_up(forwarder: C2Forwarder) -> None:
    """OBS-02: every submit ends in exactly one outcome once the forwarder rests."""
    counters = forwarder.counters()
    assert counters["submitted"] == (
        counters["delivered"]
        + counters["rejected_by_c2"]
        + counters["gave_up"]
        + counters["dropped"]
    )


def stopped_records(caplog: pytest.LogCaptureFixture) -> list[Any]:
    """Return the "C2 forwarder stopped" records."""
    return [r for r in caplog.records if hasattr(r, "undelivered")]


def test_stop_closes_the_client_and_logs_each_undelivered_payload_once(caplog):
    """DELV-08, OBS-01: in flight (attempts 1) and queued (attempts 0) drops add up."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    requests = [make_request("M001", hour) for hour in (10, 11, 12)]
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        return await never_answers(http_request)

    config = ForwarderConfig(url=C2_URL, queue_size=3, workers=1)
    forwarder, transport = build_with_transport(handler, config)
    forwarder.start()
    try:
        assert [forwarder.submit(request) for request in requests] == [True] * 3
        assert entered.wait(5)
    finally:
        forwarder.stop()

    records = outcome_records(caplog)
    assert [r.outcome for r in records] == ["dropped"] * 3
    assert {r.reason for r in records} == {"shutdown"}
    assert {r.levelno for r in records} == {logging.ERROR}
    by_chunk = {r.chunk_id: r for r in records}
    assert set(by_chunk) == {r.chunk_id for r in requests}
    assert by_chunk[requests[0].chunk_id].attempts == 1
    assert by_chunk[requests[1].chunk_id].attempts == 0
    assert by_chunk[requests[2].chunk_id].attempts == 0
    (stopped,) = stopped_records(caplog)
    assert stopped.getMessage() == "C2 forwarder stopped: undelivered=3"
    assert stopped.undelivered == 3
    assert stopped.levelno == logging.ERROR
    assert transport.closed is True
    assert forwarder.counters()["dropped"] == 3
    assert_counters_add_up(forwarder)
    assert forwarder_threads() == []


def test_stop_with_nothing_pending_logs_zero_undelivered(caplog):
    """DELV-08: an idle stop logs undelivered=0 at INFO and closes the client."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    forwarder, transport = build_with_transport(
        Script(200), ForwarderConfig(url=C2_URL)
    )
    forwarder.start()
    forwarder.stop()

    assert outcome_records(caplog) == []
    (stopped,) = stopped_records(caplog)
    assert stopped.getMessage() == "C2 forwarder stopped: undelivered=0"
    assert stopped.levelno == logging.INFO
    assert transport.closed is True
    assert_counters_add_up(forwarder)


def test_stop_during_backoff_drops_the_item_with_its_attempts(forwarders, caplog):
    """DELV-03, DELV-08: a stop inside a backoff sleep drops the item once, with 1."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    failing = make_request("M001", 10)
    healthy = make_request("M002", 10)

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        if http_request.headers["x-chunk-id"] == failing.chunk_id:
            return httpx2.Response(503)
        return httpx2.Response(200)

    blocking = BlockingSleep()
    forwarder = forwarders(handler, fake=blocking)
    forwarder.start()
    assert forwarder.submit(failing) is True
    assert blocking.sleeping.wait(5)
    # The machine on another shard is served while M001 sits in its backoff sleep.
    assert forwarder.submit(healthy) is True
    assert wait_for(lambda: forwarder.counters()["delivered"] == 1)
    forwarder.stop()

    by_chunk = {r.chunk_id: r for r in outcome_records(caplog)}
    assert len(outcome_records(caplog)) == 2
    assert by_chunk[healthy.chunk_id].outcome == "delivered"
    assert by_chunk[healthy.chunk_id].attempts == 1
    dropped = by_chunk[failing.chunk_id]
    assert dropped.outcome == "dropped"
    assert dropped.reason == "shutdown"
    assert dropped.attempts == 1
    assert dropped.status == 503
    assert blocking.delays == [1.0]
    assert forwarder.counters()["retries"] == 1
    assert_counters_add_up(forwarder)


def test_stop_is_idempotent_and_refused_from_the_forwarder_thread(forwarders, caplog):
    """DELV-08, D-02: a second stop is silent; stop() on the loop thread is refused."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001", 10)
    holder: list[C2Forwarder] = []
    refused: list[RuntimeError] = []

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        try:
            holder[0].stop()
        except RuntimeError as exc:
            refused.append(exc)
        return httpx2.Response(200)

    forwarder = forwarders(handler)
    holder.append(forwarder)
    deliver(forwarder, request)
    forwarder.stop()

    assert len(refused) == 1
    (record,) = outcome_records(caplog)
    assert record.outcome == "delivered"
    assert len(stopped_records(caplog)) == 1
    assert_counters_add_up(forwarder)


def test_start_twice_is_a_no_op_and_restart_after_stop_raises(forwarders, caplog):
    """D-02: start is idempotent, a stopped forwarder cannot restart, no thread leaks."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    forwarder = forwarders(Script(200))
    forwarder.start()
    forwarder.start()
    started = [r for r in caplog.records if "C2 forwarder started" in r.getMessage()]
    assert len(started) == 1
    assert len(forwarder_threads()) == 1
    forwarder.stop()
    assert forwarder_threads() == []
    with pytest.raises(RuntimeError):
        forwarder.start()

    never_started = forwarders(Script(200))
    never_started.stop()
    assert stopped_records(caplog) != []
    assert len(stopped_records(caplog)) == 1
    with pytest.raises(RuntimeError):
        never_started.start()
    assert forwarder_threads() == []


def test_stop_with_drain_returns_as_soon_as_idle(forwarders, caplog):
    """DELV-08, A2: a positive drain waits for pending work and no longer than that."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001", 10)
    gate = threading.Event()
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        await asyncio.to_thread(gate.wait, 5.0)
        return httpx2.Response(200)

    forwarder = forwarders(handler)
    forwarder.start()
    stopper = threading.Thread(target=lambda: forwarder.stop(drain_timeout=5))
    try:
        assert forwarder.submit(request) is True
        assert entered.wait(5)
        stopper.start()
        # stop() is waiting for the held payload, not cancelling it.
        stopper.join(0.05)
        assert stopper.is_alive()
        gate.set()
        stopper.join(5)
        assert not stopper.is_alive()
    finally:
        gate.set()
        stopper.join(5)

    (record,) = outcome_records(caplog)
    assert record.outcome == "delivered"
    (stopped,) = stopped_records(caplog)
    assert stopped.undelivered == 0
    assert_counters_add_up(forwarder)


def test_stop_without_drain_does_not_wait_for_a_held_payload(forwarders, caplog):
    """DELV-08, T-02-13: drain 0 cancels the held payload and logs it as dropped."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001", 10)
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        return await never_answers(http_request)

    forwarder = forwarders(handler)
    forwarder.start()
    assert forwarder.submit(request) is True
    assert entered.wait(5)
    forwarder.stop(drain_timeout=0)

    (record,) = outcome_records(caplog)
    assert record.outcome == "dropped"
    assert record.reason == "shutdown"
    assert record.attempts == 1
    (stopped,) = stopped_records(caplog)
    assert stopped.undelivered == 1
    assert_counters_add_up(forwarder)


def counters_records(caplog: pytest.LogCaptureFixture, kind: str) -> list[Any]:
    """Return the counters lines of one kind, "periodic" or "final" (OBS-02)."""
    return [r for r in caplog.records if getattr(r, "stats", None) == kind]


def test_counters_start_at_zero_with_every_key_in_order(forwarders):
    """OBS-02: seven keys in a fixed order, and the returned dict is a copy."""
    forwarder = forwarders(Script(200))
    counters = forwarder.counters()
    assert list(counters) == list(COUNTER_KEYS)
    assert list(COUNTER_KEYS) == [
        "submitted",
        "delivered",
        "rejected_by_c2",
        "gave_up",
        "dropped",
        "retries",
        "build_failed",
    ]
    assert set(counters.values()) == {0}
    counters["delivered"] = 99
    counters.clear()
    assert forwarder.counters() == dict.fromkeys(COUNTER_KEYS, 0)


def test_start_and_stop_without_submits_logs_zero_counters(forwarders, caplog):
    """OBS-01, OBS-02: no outcome, no periodic line, one final line with zeros."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    forwarder = forwarders(Script(200))
    forwarder.start()
    forwarder.stop()
    forwarder.stop()

    assert outcome_records(caplog) == []
    assert counters_records(caplog, "periodic") == []
    (final,) = counters_records(caplog, "final")
    assert final.levelno == logging.INFO
    assert final.getMessage() == (
        "C2 counters submitted=0 delivered=0 rejected_by_c2=0 gave_up=0 "
        "dropped=0 retries=0 build_failed=0"
    )
    assert final.counters == dict.fromkeys(COUNTER_KEYS, 0)
    (stopped,) = stopped_records(caplog)
    assert stopped.undelivered == 0
    # The final line comes after the "stopped" line.
    assert caplog.records.index(final) > caplog.records.index(stopped)


def test_periodic_counters_line_is_logged_exactly_at_the_interval(forwarders, caplog):
    """OBS-02: logged when clock - last >= interval, once per instant, none before."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    fake = FakeTime()
    times = [0.0, 59.999, 60.0, 60.0, 119.999, 120.0]
    calls: list[str] = []

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        # Time moves inside the loop thread, so each outcome sees its own instant.
        fake.now = times[len(calls)]
        calls.append(http_request.headers["x-chunk-id"])
        return httpx2.Response(200)

    config = ForwarderConfig(url=C2_URL, stats_interval_s=60.0, workers=1)
    forwarder = forwarders(handler, config=config, fake=fake)
    deliver(forwarder, *[make_request("M001", hour) for hour in range(6)])

    periodic = counters_records(caplog, "periodic")
    # Events 3 (60.0) and 6 (120.0) log; 59.999, the second 60.0 and 119.999 do not.
    assert [r.counters["delivered"] for r in periodic] == [3, 6]
    assert {r.levelno for r in periodic} == {logging.INFO}
    assert len(counters_records(caplog, "final")) == 1


def test_retries_during_an_outage_trigger_the_periodic_counters_line(
    forwarders, caplog
):
    """OBS-02: a long outage still produces counters lines through its retries."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    config = ForwarderConfig(
        url=C2_URL, max_attempts=100, max_total_s=1000.0, stats_interval_s=60.0
    )
    forwarder = forwarders(Script(503), config=config)
    deliver(forwarder, make_request())

    periodic = counters_records(caplog, "periodic")
    assert periodic
    (gave_up,) = outcome_records(caplog)
    assert gave_up.outcome == "gave_up"
    assert caplog.records.index(periodic[0]) < caplog.records.index(gave_up)
    assert periodic[0].counters["retries"] >= 1
    assert periodic[0].counters["delivered"] == 0


def run_mixed(forwarders, caplog) -> C2Forwarder:
    """Deliver, reject, give up on and drop one payload each; return the forwarder."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    delivered = make_request("M001", 10)
    rejected = make_request("M002", 10)
    failing = make_request("M003", 10)

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        chunk_id = http_request.headers["x-chunk-id"]
        if chunk_id == rejected.chunk_id:
            return httpx2.Response(422, text="rejected by the test C2")
        if chunk_id == failing.chunk_id:
            return httpx2.Response(503)
        return httpx2.Response(200)

    forwarder = forwarders(handler, config=ForwarderConfig(url=C2_URL, max_attempts=2))
    forwarder.start()
    assert forwarder.submit(delivered) is True
    assert forwarder.submit(rejected) is True
    assert forwarder.submit(failing) is True
    assert forwarder.submit(None) is False
    assert forwarder.wait_idle(5) is True
    forwarder.stop()
    return forwarder


def test_counters_match_outcomes_after_a_mixed_run(forwarders, caplog):
    """OBS-01, OBS-02: counters add up to the submits and match the outcome records."""
    forwarder = run_mixed(forwarders, caplog)

    assert forwarder.counters() == {
        "submitted": 4,
        "delivered": 1,
        "rejected_by_c2": 1,
        "gave_up": 1,
        "dropped": 1,
        "retries": 1,
        "build_failed": 0,
    }
    assert_counters_add_up(forwarder)
    records = outcome_records(caplog)
    assert sorted(r.outcome for r in records) == [
        "delivered",
        "dropped",
        "gave_up",
        "rejected_by_c2",
    ]
    (final,) = counters_records(caplog, "final")
    assert final.counters == forwarder.counters()


def test_no_payload_content_is_logged(forwarders, caplog):
    """T-02-14: only ids, counts and statuses reach the log, never readings."""
    run_mixed(forwarders, caplog)

    assert caplog.records
    for record in caplog.records:
        text = record.getMessage() + (record.exc_text or "")
        for word in ("readings", "schema_version", "temperature"):
            assert word not in text


@pytest.mark.parametrize(
    "bad",
    [
        {"workers": 0},
        {"queue_size": 0},
        {"max_attempts": 0},
        {"connect_timeout_s": 0.0},
        {"read_timeout_s": -1.0},
        {"write_timeout_s": float("nan")},
        {"pool_timeout_s": float("inf")},
        {"max_total_s": 0.0},
        {"backoff_base_s": 0.0},
        {"backoff_cap_s": float("inf")},
        {"stats_interval_s": 0.0},
        {"shutdown_drain_s": -0.1},
        {"shutdown_drain_s": float("nan")},
    ],
)
def test_forwarder_config_refuses_values_the_forwarder_cannot_run_with(bad):
    """WR-02: a directly built config is validated, so shard_for never divides by 0."""
    with pytest.raises(ValueError, match=next(iter(bad))):
        ForwarderConfig(url=C2_URL, **bad)


def test_forwarder_config_accepts_the_smallest_valid_values():
    """WR-02: 1 is the smallest count, a tiny time is fine, a drain of 0 is fine."""
    config = ForwarderConfig(
        url=C2_URL,
        workers=1,
        queue_size=1,
        max_attempts=1,
        connect_timeout_s=0.001,
        shutdown_drain_s=0.0,
    )
    assert config.workers == 1


def test_enqueue_failure_gives_the_item_one_outcome_and_frees_its_slot(
    forwarders, caplog
):
    """WR-02: a failing _enqueue callback cannot leak a pending slot or lose the item."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    request = make_request("M001", 10)
    forwarder = forwarders(
        Script(200), config=ForwarderConfig(url=C2_URL, queue_size=1)
    )
    forwarder.start()
    # Simulates "queues missing": shard_for/queue access raises on the loop thread.
    forwarder._queues = []
    assert forwarder.submit(request) is True
    assert forwarder.wait_idle(5) is True
    forwarder.stop()

    (record,) = outcome_records(caplog)
    assert record.outcome == "gave_up"
    assert record.reason == "internal_error"
    assert record.attempts == 0
    assert record.chunk_id == request.chunk_id
    assert_counters_add_up(forwarder)
    assert forwarder.counters()["gave_up"] == 1


def test_failure_after_the_outcome_does_not_count_the_item_twice(forwarders, caplog):
    """WR-02: if _terminal's tail raises, the worker's handler adds no second outcome."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    requests = [make_request("M001", 10), make_request("M001", 11)]
    forwarder = forwarders(Script(200), config=ForwarderConfig(url=C2_URL, workers=1))
    real = forwarder._maybe_log_stats
    raised: list[bool] = []

    def failing_once() -> None:
        if not raised:
            raised.append(True)
            raise RuntimeError("logging filter bug")
        real()

    forwarder._maybe_log_stats = failing_once
    deliver(forwarder, *requests)

    counters = forwarder.counters()
    assert counters["delivered"] == 2
    assert counters["gave_up"] == 0
    assert_counters_add_up(forwarder)
    assert [r.outcome for r in outcome_records(caplog)] == ["delivered", "delivered"]
    failed = [r for r in caplog.records if "failed after its outcome" in r.getMessage()]
    assert len(failed) == 1


def test_loop_that_ends_unexpectedly_still_accounts_for_every_accepted_item(
    forwarders, caplog
):
    """WR-02: a crashed loop drops each leftover once, and no submit is accepted after."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    requests = [make_request("M001", hour) for hour in (10, 11, 12)]
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        return await never_answers(http_request)

    forwarder = forwarders(handler, config=ForwarderConfig(url=C2_URL, workers=1))
    forwarder.start()
    assert [forwarder.submit(request) for request in requests] == [True] * 3
    assert entered.wait(5)
    loop = forwarder._loop
    assert loop is not None
    # Stopping the loop under asyncio.run makes run() raise: an unexpected end.
    loop.call_soon_threadsafe(loop.stop)

    assert forwarder.wait_idle(5) is True
    assert wait_for(lambda: not forwarder_threads())
    records = outcome_records(caplog)
    assert sorted(r.chunk_id for r in records) == sorted(r.chunk_id for r in requests)
    assert {r.outcome for r in records} == {"dropped"}
    assert_counters_add_up(forwarder)
    assert forwarder.submit(make_request("M001", 13)) is False


def test_invalid_url_error_gives_up_once_without_a_traceback(forwarders, caplog):
    """WR-03: a permanent URL fault is not retried and does not log a traceback."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    calls: list[str] = []
    fake = FakeTime()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        calls.append(http_request.headers["x-chunk-id"])
        raise httpx2.InvalidURL("bad url")

    forwarder = forwarders(handler, fake=fake)
    deliver(forwarder, make_request())

    assert len(calls) == 1
    assert fake.delays == []
    (record,) = outcome_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.outcome == "gave_up"
    assert record.reason == "invalid_url"
    assert record.status == "InvalidURL"
    assert record.attempts == 1
    assert not record.exc_info
    assert forwarder.counters()["retries"] == 0


def test_stop_that_timed_out_logs_its_summary_on_a_later_call(monkeypatch, caplog):
    """WR-04, DELV-08: a join timeout loses nothing; the next stop() logs it once."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    gate = threading.Event()
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        # Blocks the loop thread itself, so it cannot see the stop request.
        gate.wait(5.0)
        return httpx2.Response(200)

    forwarder, _ = build_with_transport(handler, ForwarderConfig(url=C2_URL, workers=1))
    forwarder.start()
    monkeypatch.setattr(forwarder_module, "STOP_JOIN_TIMEOUT_S", 0.05)
    try:
        assert forwarder.submit(make_request("M001", 10)) is True
        assert entered.wait(5)
        forwarder.stop()
        assert stopped_records(caplog) == []
        assert [r for r in caplog.records if "did not stop" in r.getMessage()]

        gate.set()
        assert wait_for(lambda: not forwarder_threads())
        forwarder.stop()
        forwarder.stop()
    finally:
        gate.set()
        forwarder.stop()

    (stopped,) = stopped_records(caplog)
    assert stopped.undelivered == forwarder.counters()["dropped"]
    assert len(counters_records(caplog, "final")) == 1
    assert_counters_add_up(forwarder)


def test_overlapping_stop_waits_for_the_drain_without_a_false_failure(
    monkeypatch, caplog
):
    """WR-04: a second stop() during a long drain does not log "did not stop"."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    gate = threading.Event()
    entered = threading.Event()

    async def handler(http_request: httpx2.Request) -> httpx2.Response:
        entered.set()
        await asyncio.to_thread(gate.wait, 5.0)
        return httpx2.Response(200)

    forwarder, _ = build_with_transport(handler, ForwarderConfig(url=C2_URL))
    forwarder.start()
    monkeypatch.setattr(forwarder_module, "STOP_JOIN_TIMEOUT_S", 0.1)
    first = threading.Thread(target=lambda: forwarder.stop(drain_timeout=3))
    second = threading.Thread(target=forwarder.stop)
    try:
        assert forwarder.submit(make_request("M001", 10)) is True
        assert entered.wait(5)
        first.start()
        assert wait_for(lambda: forwarder._state == "stopping")
        second.start()
        # Longer than the join timeout: the second call is waiting for the drain.
        second.join(0.4)
        assert second.is_alive()
        gate.set()
        first.join(5)
        second.join(5)
        assert not first.is_alive()
        assert not second.is_alive()
    finally:
        gate.set()
        first.join(5)
        second.join(5)
        forwarder.stop()

    assert not [r for r in caplog.records if "did not stop" in r.getMessage()]
    (stopped,) = stopped_records(caplog)
    assert stopped.undelivered == 0
    assert len(counters_records(caplog, "final")) == 1
    assert forwarder.counters()["delivered"] == 1
