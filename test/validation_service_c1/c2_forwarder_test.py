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
import zlib
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest

from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import build_c2_requests
from validation_service_c1.c2_forwarder import (
    C2Forwarder,
    ForwarderConfig,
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
    [httpx2.ConnectError, httpx2.ReadTimeout, 408, 429, 500, 502, 503, 504],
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


def test_rejected_detail_is_a_truncated_repr_of_the_response_body(forwarders, caplog):
    """DELV-04, T-02-05: C2's body cannot forge log lines or flood the log."""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error")
    script = Script(400, body="bad\ninjected line" * 50)
    forwarder = forwarders(script)
    deliver(forwarder, make_request())

    (record,) = outcome_records(caplog)
    message = record.getMessage()
    assert "\n" not in message
    assert "injected line" in message
    assert len(message) < 600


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
