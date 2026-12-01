"""Delivery of C1's per-machine requests to C2, without any web framework.

The forwarder POSTs each ``MachineDataRequest`` to ``{C2_URL}/api/v1/data``. It
owns its asyncio loop in one daemon thread, so it starts, stops and is tested
without FastAPI (D-01, D-02). The public API is synchronous: ``submit`` is
thread-safe and never blocks (D-03). The body that goes to C2 always comes from
``RequestBase.to_wire_json()`` at submit time (WR-01), so a request that was
changed in place after it was built is refused instead of sent. Environment
variables are read only when ``config_from_env`` / ``build_forwarder_from_env``
is called, never at import.
"""

import asyncio
import logging
import math
import os
import random
import threading
import time
import zlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal
from urllib.parse import urlsplit

import httpx2

from .c2_client.models import MachineDataRequest

logger = logging.getLogger("uvicorn.error")

C2_DATA_PATH = "/api/v1/data"
THREAD_NAME = "c2-forwarder"

DEFAULT_CONNECT_TIMEOUT_S = 3.0
DEFAULT_READ_TIMEOUT_S = 10.0
DEFAULT_WRITE_TIMEOUT_S = 5.0
DEFAULT_POOL_TIMEOUT_S = 5.0
DEFAULT_MAX_ATTEMPTS = 10
DEFAULT_MAX_TOTAL_S = 120.0
DEFAULT_BACKOFF_BASE_S = 1.0
DEFAULT_BACKOFF_CAP_S = 30.0
DEFAULT_QUEUE_SIZE = 1000
DEFAULT_WORKERS = 4
DEFAULT_STATS_INTERVAL_S = 60.0
# Azure gives custom containers only seconds before SIGKILL, so no drain by default.
DEFAULT_SHUTDOWN_DRAIN_S = 0.0

# Longest piece of an error summary that is logged (see _error_summary).
RESPONSE_DETAIL_MAX_CHARS = 200
# C2's response body is never logged: a 422 from a FastAPI service echoes the
# request ("input"), which holds sensor readings (T-02-14). Only these two headers
# are described, repr()-quoted and cut, so line breaks in them cannot forge lines.
RESPONSE_HEADER_MAX_CHARS = 60
# Most bytes of C2's answer that are read; the body is not used (see above).
RESPONSE_BODY_MAX_BYTES = 64 * 1024
STOP_JOIN_TIMEOUT_S = 10.0

ENV_VARS = (
    "C2_URL",
    "C2_CONNECT_TIMEOUT_S",
    "C2_READ_TIMEOUT_S",
    "C2_WRITE_TIMEOUT_S",
    "C2_POOL_TIMEOUT_S",
    "C2_MAX_ATTEMPTS",
    "C2_MAX_TOTAL_S",
    "C2_BACKOFF_BASE_S",
    "C2_BACKOFF_CAP_S",
    "C2_QUEUE_SIZE",
    "C2_WORKERS",
    "C2_STATS_INTERVAL_S",
    "C2_SHUTDOWN_DRAIN_S",
)

# Largest accepted value of each numeric knob. A value above it is a mistake (an
# extra zero) that would exhaust memory or CPU at start-up, so it is handled like
# any other invalid value: one WARNING and the default (WR-05). The smallest
# values are checked where each knob is read.
ENV_MAXIMA: dict[str, float] = {
    "C2_CONNECT_TIMEOUT_S": 3600.0,
    "C2_READ_TIMEOUT_S": 3600.0,
    "C2_WRITE_TIMEOUT_S": 3600.0,
    "C2_POOL_TIMEOUT_S": 3600.0,
    "C2_MAX_ATTEMPTS": 1000,
    "C2_MAX_TOTAL_S": 86_400.0,
    "C2_BACKOFF_BASE_S": 3600.0,
    "C2_BACKOFF_CAP_S": 3600.0,
    "C2_QUEUE_SIZE": 100_000,
    "C2_WORKERS": 64,
    "C2_STATS_INTERVAL_S": 86_400.0,
    "C2_SHUTDOWN_DRAIN_S": 600.0,
}

# build_failed belongs to the OBS-01 outcome vocabulary, but the code path that
# raises it (a payload build failure, DELV-07) is Phase 3's. It is listed now so
# the counter shape does not change later.
COUNTER_KEYS = (
    "submitted",
    "delivered",
    "rejected_by_c2",
    "gave_up",
    "dropped",
    "retries",
    "build_failed",
)


@dataclass(frozen=True, slots=True)
class ForwarderConfig:
    """Settings of one forwarder.

    Attributes:
        url: Full endpoint, already ending in ``/api/v1/data``.
        connect_timeout_s: HTTP connect timeout in seconds.
        read_timeout_s: HTTP read timeout in seconds.
        write_timeout_s: HTTP write timeout in seconds.
        pool_timeout_s: Timeout for getting a pooled connection in seconds.
        max_attempts: Maximum HTTP attempts per payload.
        max_total_s: Time budget per payload, counted from its first attempt.
        backoff_base_s: First backoff ceiling in seconds.
        backoff_cap_s: Largest backoff ceiling in seconds.
        queue_size: Maximum number of accepted payloads not yet finished.
        workers: Number of delivery workers (shards).
        stats_interval_s: Interval of the periodic counters log line.
        shutdown_drain_s: How long stop() waits for pending payloads (0 = no wait).
    """

    url: str
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    read_timeout_s: float = DEFAULT_READ_TIMEOUT_S
    write_timeout_s: float = DEFAULT_WRITE_TIMEOUT_S
    pool_timeout_s: float = DEFAULT_POOL_TIMEOUT_S
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    max_total_s: float = DEFAULT_MAX_TOTAL_S
    backoff_base_s: float = DEFAULT_BACKOFF_BASE_S
    backoff_cap_s: float = DEFAULT_BACKOFF_CAP_S
    queue_size: int = DEFAULT_QUEUE_SIZE
    workers: int = DEFAULT_WORKERS
    stats_interval_s: float = DEFAULT_STATS_INTERVAL_S
    shutdown_drain_s: float = DEFAULT_SHUTDOWN_DRAIN_S

    def __post_init__(self) -> None:
        """Refuse settings the forwarder cannot run with (WR-02).

        ``config_from_env`` only produces valid values, so this guards the other
        way to build a config: directly. A zero worker count, for example, would
        otherwise fail in ``shard_for`` for every accepted payload.

        Raises:
            ValueError: If a count is below 1, or a time is not a finite number
                above 0 (the shutdown drain may be 0).
        """
        for name in ("max_attempts", "queue_size", "workers"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        for name in (
            "connect_timeout_s",
            "read_timeout_s",
            "write_timeout_s",
            "pool_timeout_s",
            "max_total_s",
            "backoff_base_s",
            "backoff_cap_s",
            "stats_interval_s",
        ):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a finite number above 0")
        if not (math.isfinite(self.shutdown_drain_s) and self.shutdown_drain_s >= 0):
            raise ValueError("shutdown_drain_s must be a finite number of 0 or more")


@dataclass(slots=True, eq=False)
class _Item:
    """One queued payload; the same bytes are sent on every attempt.

    ``finished`` is set by ``_terminal`` under the forwarder's lock, so an item
    gets exactly one outcome even when a failure follows its outcome (WR-02).
    """

    machine_id: str
    chunk_id: str
    body: bytes
    finished: bool = False


@dataclass(slots=True)
class _Progress:
    """What a delivery has done so far, readable by a cancellation handler."""

    attempts: int = 0
    last_status: int | str | None = None


def shard_for(machine_id: str, workers: int) -> int:
    """Map a machine to a worker so one machine always uses the same worker.

    ``M<number>`` maps by its number, which is balanced for M001..M020 and stable
    across processes. Python's built-in ``hash`` is salted per process, so it is
    never used here.

    Args:
        machine_id: Machine id such as ``M007``.
        workers: Number of workers.

    Returns:
        The worker index, from 0 to workers - 1.
    """
    number = machine_id[1:]
    if machine_id[:1] == "M" and number.isascii() and number.isdigit():
        return int(number) % workers
    return zlib.crc32(machine_id.encode()) % workers


# Only these 4xx statuses mean "try again later"; every other 4xx is final.
RETRYABLE_STATUSES = frozenset(
    {HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS}
)

# 2 ** 63 already dwarfs any sensible cap; clamping the exponent keeps a huge
# retry number from raising OverflowError in the float multiplication.
MAX_BACKOFF_EXPONENT = 62


def classify(status: int) -> Literal["delivered", "retry", "rejected"]:
    """Decide what an HTTP status means for a payload.

    Args:
        status: The status code C2 answered with.

    Returns:
        ``delivered`` for every 2xx, ``retry`` for 408, 429 and every status from
        500 up, ``rejected`` for everything else (1xx, 3xx and the other 4xx,
        which are sent once and never followed).
    """
    if HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
        return "delivered"
    if status in RETRYABLE_STATUSES or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return "retry"
    return "rejected"


def backoff_delay(
    retry_number: int, base_s: float, cap_s: float, rng_value: float
) -> float:
    """Return the wait before the next attempt (capped exponential, equal jitter).

    The ceiling doubles from ``base_s`` up to ``cap_s``; the delay is the lower
    half of the ceiling plus a random share of the upper half, so it is never 0
    (a dead C2 is not hammered) and never above the cap.

    Args:
        retry_number: 1 for the wait after the first failed attempt, then 2, ...
        base_s: Ceiling of the first wait in seconds.
        cap_s: Largest ceiling in seconds.
        rng_value: Random number in [0, 1] (injected so tests are exact).

    Returns:
        The delay in seconds.
    """
    exponent = min(retry_number - 1, MAX_BACKOFF_EXPONENT)
    ceiling = min(cap_s, base_s * 2**exponent)
    return ceiling / 2 + rng_value * ceiling / 2


def retry_after_seconds(value: str | None) -> float | None:
    """Read a ``Retry-After`` header that is a whole number of seconds.

    Args:
        value: The header value, or None when the header is absent.

    Returns:
        The seconds, or None for anything else (an HTTP date, a negative or
        decimal number, empty text), which is ignored.
    """
    if value is None:
        return None
    text = value.strip()
    if text.isascii() and text.isdigit():
        return float(text)
    return None


# Longest piece of an operator's bad value that is quoted back in a warning.
CONFIG_VALUE_MAX_CHARS = 40


def _warn_invalid(name: str, raw: str, rule: str, default: float) -> None:
    """Log one WARNING that names the variable, the bad value and the default used."""
    logger.warning(
        "C2 config: %s=%r is invalid (%s); using default %s",
        name,
        raw[:CONFIG_VALUE_MAX_CHARS],
        rule,
        default,
        extra={"env_var": name},
    )


def _read_int(environ: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    """Read an integer knob; a bad value falls back to the default with a WARNING.

    Fractional and exponent forms such as ``2.5`` or ``1e3`` are rejected, not
    truncated. A missing, empty or blank value silently gives the default.
    """
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        value = None
    maximum = int(ENV_MAXIMA[name])
    if value is None or not minimum <= value <= maximum:
        _warn_invalid(
            name, raw, f"expected an integer from {minimum} to {maximum}", default
        )
        return default
    return value


def _read_float(
    environ: Mapping[str, str],
    name: str,
    default: float,
    minimum: float,
    minimum_allowed: bool,
) -> float:
    """Read a float knob; a bad value falls back to the default with a WARNING.

    ``nan``, ``inf`` and ``-inf`` parse as floats, so they are rejected through
    ``math.isfinite``. A missing, empty or blank value silently gives the default.
    """
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        value = None
    maximum = ENV_MAXIMA[name]
    in_range = value is not None and math.isfinite(value)
    if in_range and value is not None:
        in_range = value >= minimum if minimum_allowed else value > minimum
        in_range = in_range and value <= maximum
    if value is None or not in_range:
        relation = ">=" if minimum_allowed else ">"
        _warn_invalid(
            name,
            raw,
            f"expected a finite number {relation} {minimum:g} and <= {maximum:g}",
            default,
        )
        return default
    return value


def _validate_base_url(raw: str) -> tuple[str | None, str | None]:
    """Check a C2_URL value once, at config time.

    A malformed URL would otherwise fail on every payload as an
    ``UnsupportedProtocol`` transport error and be retried each time.

    Args:
        raw: The raw ``C2_URL`` value.

    Returns:
        ``(base, None)`` with whitespace and trailing slashes removed, or
        ``(None, problem)`` where the problem never repeats the value.
    """
    base = raw.strip().rstrip("/")
    try:
        parts = urlsplit(base)
        if parts.scheme.lower() not in ("http", "https"):
            return None, "scheme must be http or https"
        if not parts.hostname:
            return None, "host is missing"
        if "?" in base or "#" in base:
            return None, "query or fragment is not allowed"
        parts.port  # noqa: B018 - reading it raises ValueError for a bad port
    except ValueError:
        return None, "port is invalid"
    try:
        # The HTTP client's own parser, so a value it would refuse on every
        # payload (a control character, for example) is refused here, once.
        httpx2.URL(base + C2_DATA_PATH)
    except httpx2.InvalidURL:
        return None, "URL is not accepted by the HTTP client"
    return base, None


def config_from_env(environ: Mapping[str, str]) -> ForwarderConfig | None:
    """Read the forwarder settings from a mapping of environment variables.

    Only the given mapping is read, so two calls with different mappings give
    independent results. A bad numeric value never stops the service: it falls
    back to its default with one WARNING. A ``C2_URL`` that already ends in
    ``/api/v1/data`` is not special-cased, so the path is appended again.

    Args:
        environ: The variables to read, normally ``os.environ``.

    Returns:
        The settings, or None when forwarding is disabled: ``C2_URL`` unset or
        blank (one INFO line) or not a valid http(s) base URL (one ERROR line
        that does not repeat the value).
    """
    raw_url = environ.get("C2_URL")
    if raw_url is None or not raw_url.strip():
        logger.info("C2 forwarding disabled: C2_URL is not set")
        return None
    base, problem = _validate_base_url(raw_url)
    if base is None:
        logger.error(
            "C2 forwarding disabled: C2_URL is not a valid http(s) base URL (%s)",
            problem,
        )
        return None
    backoff_base_s = _read_float(
        environ, "C2_BACKOFF_BASE_S", DEFAULT_BACKOFF_BASE_S, 0.0, False
    )
    backoff_cap_s = _read_float(
        environ, "C2_BACKOFF_CAP_S", DEFAULT_BACKOFF_CAP_S, 0.0, False
    )
    if backoff_cap_s < backoff_base_s:
        logger.warning(
            "C2 config: C2_BACKOFF_CAP_S=%s is below C2_BACKOFF_BASE_S=%s; "
            "using the base",
            backoff_cap_s,
            backoff_base_s,
            extra={"env_var": "C2_BACKOFF_CAP_S"},
        )
        backoff_cap_s = backoff_base_s
    return ForwarderConfig(
        url=base + C2_DATA_PATH,
        connect_timeout_s=_read_float(
            environ, "C2_CONNECT_TIMEOUT_S", DEFAULT_CONNECT_TIMEOUT_S, 0.0, False
        ),
        read_timeout_s=_read_float(
            environ, "C2_READ_TIMEOUT_S", DEFAULT_READ_TIMEOUT_S, 0.0, False
        ),
        write_timeout_s=_read_float(
            environ, "C2_WRITE_TIMEOUT_S", DEFAULT_WRITE_TIMEOUT_S, 0.0, False
        ),
        pool_timeout_s=_read_float(
            environ, "C2_POOL_TIMEOUT_S", DEFAULT_POOL_TIMEOUT_S, 0.0, False
        ),
        max_attempts=_read_int(environ, "C2_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS, 1),
        max_total_s=_read_float(
            environ, "C2_MAX_TOTAL_S", DEFAULT_MAX_TOTAL_S, 0.0, False
        ),
        backoff_base_s=backoff_base_s,
        backoff_cap_s=backoff_cap_s,
        queue_size=_read_int(environ, "C2_QUEUE_SIZE", DEFAULT_QUEUE_SIZE, 1),
        workers=_read_int(environ, "C2_WORKERS", DEFAULT_WORKERS, 1),
        stats_interval_s=_read_float(
            environ, "C2_STATS_INTERVAL_S", DEFAULT_STATS_INTERVAL_S, 0.0, False
        ),
        shutdown_drain_s=_read_float(
            environ, "C2_SHUTDOWN_DRAIN_S", DEFAULT_SHUTDOWN_DRAIN_S, 0.0, True
        ),
    )


def build_forwarder_from_env(
    environ: Mapping[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
    rng: Callable[[], float] | None = None,
) -> "C2Forwarder | None":
    """Build a forwarder from environment variables, or None when disabled.

    Args:
        environ: The variables to read. ``os.environ`` is read, at call time, only
            when this is None.
        transport: Replacement HTTP transport (tests pass a mock).
        sleep: Replacement for the backoff sleep (tests pass a fake).
        clock: Replacement for the monotonic clock (tests pass a fake).
        rng: Replacement for the jitter source, returning a float in [0, 1].

    Returns:
        A forwarder that is not started yet, or None when forwarding is disabled.
    """
    config = config_from_env(os.environ if environ is None else environ)
    if config is None:
        return None
    return C2Forwarder(config, transport=transport, sleep=sleep, clock=clock, rng=rng)


async def _real_sleep(delay: float) -> None:
    await asyncio.sleep(delay)


async def _discard_body(response: httpx2.Response) -> None:
    """Read at most RESPONSE_BODY_MAX_BYTES of an answer that is not used.

    A small body is read completely so the connection can be reused; a larger
    one is left unread and the connection is closed with the response, so a huge
    body is never held in memory (WR-01). A response whose body a test transport
    already buffered has nothing left to read.
    """
    if response.is_stream_consumed:
        return
    read = 0
    async for chunk in response.aiter_raw():
        read += len(chunk)
        if read >= RESPONSE_BODY_MAX_BYTES:
            break


def _target_for_log(url: str) -> str:
    """Return scheme, host and port only, so userinfo, path and query stay out."""
    parts = urlsplit(url)
    host = parts.hostname or "?"
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


class C2Forwarder:
    """Delivers requests to C2 from its own asyncio loop in one daemon thread.

    ``submit`` may be called from any thread and never blocks or raises.
    ``start`` and ``stop`` block their caller briefly (start waits until the loop
    is ready, stop joins the thread), which matters for Phase 3's lifespan hook.

    Ordering (DELV-05): ``shard_for`` sends one machine to exactly one worker, so
    that machine's payloads are sent in submission order, and a give-up does not
    stop the next payload. Different shards are served concurrently on the one
    loop, so a slow machine does not hold up machines on other shards.

    Bound (DELV-06): at most ``queue_size`` payloads are accepted and not yet
    finished (queued, in flight or waiting to retry), counted over all shards
    together. A further ``submit`` returns False at once and logs one ERROR
    ``dropped reason=queue_full``. The new payload is the one dropped; accepted
    payloads are never evicted.

    Shutdown (WR-06): a payload dropped with ``reason=shutdown`` and ``attempts``
    of 1 or more has an unknown outcome, because C2 may have received the request
    before the cancellation. The same ``X-Chunk-Id`` is sent on every attempt so
    that C2 can de-duplicate; whether it does is for the C2 contract to settle.

    Accepted limit (T-02-12): inside one shard a payload that always fails holds
    its worker for about 138 s with the default settings (120 s retry budget plus
    the last attempt, which is cut off after the sum of its four timeouts, 18 s by
    default, even when C2 trickles its answer), which delays the other machines
    on that shard.
    """

    def __init__(
        self,
        config: ForwarderConfig,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
        rng: Callable[[], float] | None = None,
    ):
        """Prepare a forwarder; nothing runs until ``start``.

        Args:
            config: The settings.
            transport: Replacement HTTP transport (tests pass a mock).
            sleep: Replacement for the backoff sleep (tests pass a fake).
            clock: Replacement for the monotonic clock (tests pass a fake).
            rng: Replacement for the jitter source, returning a float in [0, 1].
        """
        self._config = config
        self._transport = transport
        self._sleep = sleep or _real_sleep
        self._clock = clock or time.monotonic
        self._rng = rng or random.random
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._ready = threading.Event()
        self._state = "new"
        # How long a stop() that overlaps the first one waits for the thread.
        self._join_budget_s = STOP_JOIN_TIMEOUT_S
        # The summary lines of stop() are logged once; see _finish_stop.
        self._summary_logged = False
        self._summary_done = threading.Event()
        self._pending = 0
        # Accepted items without an outcome yet, so that nothing is lost when the
        # loop ends without draining (WR-02). Guarded by the lock.
        self._unfinished: set[_Item] = set()
        # Payloads logged as dropped reason=shutdown; this is the undelivered count.
        self._shutdown_drops = 0
        self._counters = dict.fromkeys(COUNTER_KEYS, 0)
        # Instant of the last counters line; start() sets it again.
        self._last_stats = self._clock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_event: asyncio.Event | None = None
        self._queues: list[asyncio.Queue[_Item]] = []
        # Created inside the forwarder loop, so its pool belongs to that loop.
        self._client: httpx2.AsyncClient | None = None
        self._startup_error: BaseException | None = None

    @property
    def config(self) -> ForwarderConfig:
        """The settings this forwarder was built with."""
        return self._config

    def start(self) -> None:
        """Start the loop thread and wait until it is ready.

        Returns at once when already running. Blocks for milliseconds.

        Raises:
            RuntimeError: If the forwarder was stopped, or the loop failed to start.
        """
        with self._lock:
            if self._state == "running":
                return
            if self._state != "new":
                raise RuntimeError("a stopped C2Forwarder cannot be restarted")
            self._state = "running"
            self._last_stats = self._clock()
            self._thread = threading.Thread(
                target=self._run, name=THREAD_NAME, daemon=True
            )
            self._thread.start()
        ready = self._ready.wait(STOP_JOIN_TIMEOUT_S)
        if self._startup_error is not None or not ready:
            with self._lock:
                self._state = "stopped"
                # Nothing ran, so there is nothing for stop() to summarise.
                self._summary_logged = True
            self._summary_done.set()
            raise RuntimeError("the C2 forwarder did not start") from (
                self._startup_error
            )
        config = self._config
        logger.info(
            "C2 forwarder started: target=%s workers=%d queue_size=%d "
            "max_attempts=%d max_total_s=%s",
            _target_for_log(config.url),
            config.workers,
            config.queue_size,
            config.max_attempts,
            config.max_total_s,
        )

    def submit(self, request: MachineDataRequest) -> bool:
        """Hand one request over for delivery. Thread-safe, non-blocking, no raise.

        The body is serialised here with ``to_wire_json`` (which validates the
        request's current content again) and queued as immutable bytes.

        Args:
            request: The request built for one machine.

        Returns:
            True when the request was accepted; False when it was dropped (the
            drop is logged once at ERROR).
        """
        with self._lock:
            self._counters["submitted"] += 1
        try:
            body = request.to_wire_json().encode()
            item = _Item(request.machine_id, request.chunk_id, body)
        except Exception as exc:  # noqa: BLE001 - submit must never raise (D-03)
            # No traceback: a validation error would quote the readings.
            self._terminal(
                (
                    str(getattr(request, "chunk_id", "-")),
                    str(getattr(request, "machine_id", "-")),
                ),
                "dropped",
                0,
                None,
                reason="invalid_request",
                detail=repr(_error_summary(exc)),
                accepted=False,
            )
            return False
        reason = None
        with self._lock:
            loop = self._loop
            if self._state != "running" or loop is None:
                reason = "not_running"
            elif self._pending >= self._config.queue_size:
                # Decided here, under the lock and on the caller's thread, so a
                # full backlog is refused at once (D-03). An asyncio queue limit
                # would only be seen on the loop thread, too late to say False.
                reason = "queue_full"
            else:
                # Scheduled while holding the lock, so every accepted item is on
                # the loop before any stop callback (no orphaned items).
                try:
                    loop.call_soon_threadsafe(self._enqueue, item)
                except RuntimeError:
                    reason = "not_running"
                else:
                    self._pending += 1
                    self._unfinished.add(item)
        if reason is not None:
            self._terminal(item, "dropped", 0, None, reason=reason, accepted=False)
            return False
        return True

    def wait_idle(self, timeout: float) -> bool:
        """Wait until every accepted payload has reached a terminal outcome.

        Args:
            timeout: Longest wait in seconds.

        Returns:
            True when nothing is pending, False when the timeout passed first.
        """
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def counters(self) -> dict[str, int]:
        """Return a copy of the counters, in COUNTER_KEYS order."""
        with self._lock:
            return {key: self._counters[key] for key in COUNTER_KEYS}

    def stop(self, drain_timeout: float | None = None) -> None:
        """Stop the loop thread, close the HTTP client and wait for the thread.

        New submits are refused at once. With a drain above 0 this first waits
        until every accepted payload is finished or the drain has passed (it
        returns as soon as nothing is pending). Whatever is still undelivered is
        then logged one by one as ``dropped reason=shutdown`` and counted in the
        ``undelivered`` line. Safe to call more than once and from several
        threads: whichever call first sees the thread gone logs the ``undelivered``
        and the final counters lines, exactly once, even if an earlier call gave
        up waiting. A call that overlaps the one doing the stop waits for the
        thread for the drain plus STOP_JOIN_TIMEOUT_S, so it does not report a
        failure while the drain is still running. Blocks the caller for the drain
        plus a few milliseconds, and for at most STOP_JOIN_TIMEOUT_S for the
        thread after the drain. Phase 3 calls it from the lifespan; wrap it in a
        thread if a drain is ever enabled, because the wait would block the event
        loop it runs on.

        Args:
            drain_timeout: Seconds to wait for pending payloads. None uses
                ``config.shutdown_drain_s`` (0 by default: Azure gives custom
                containers only seconds before SIGKILL).

        Raises:
            RuntimeError: If called from the forwarder thread (it would deadlock).
        """
        if self._thread is not None and threading.current_thread() is self._thread:
            raise RuntimeError("stop() must not be called from the forwarder thread")
        drain = 0.0
        with self._lock:
            thread = self._thread
            if self._state == "new":
                self._state = "stopped"
                return
            was_running = self._state == "running"
            if was_running:
                # New submits now drop with not_running.
                self._state = "stopping"
                drain = (
                    self._config.shutdown_drain_s
                    if drain_timeout is None
                    else drain_timeout
                )
                self._join_budget_s = drain + STOP_JOIN_TIMEOUT_S
            # The first call waits for the thread after its own drain; a later
            # call may arrive while that drain is still running.
            join_timeout = STOP_JOIN_TIMEOUT_S if was_running else self._join_budget_s
        if thread is None:
            return
        if was_running:
            if drain > 0:
                self.wait_idle(drain)
            with self._lock:
                loop, stop_event = self._loop, self._stop_event
                if loop is not None and stop_event is not None:
                    try:
                        loop.call_soon_threadsafe(stop_event.set)
                    except RuntimeError:
                        pass  # the loop is already closed, so it has stopped
        thread.join(join_timeout)
        if thread.is_alive():
            logger.error("C2 forwarder thread did not stop within %ss", join_timeout)
            return
        self._finish_stop()

    def _finish_stop(self) -> None:
        """Log the undelivered and final counters lines once, after the thread ended.

        Every call that sees the thread gone ends up here; the first one logs and
        the others wait until it is done, so a returned ``stop()`` always means
        that the summary exists.
        """
        with self._lock:
            self._state = "stopped"
            first = not self._summary_logged
            self._summary_logged = True
            undelivered = self._shutdown_drops
        if not first:
            self._summary_done.wait(STOP_JOIN_TIMEOUT_S)
            return
        try:
            logger.log(
                logging.ERROR if undelivered else logging.INFO,
                "C2 forwarder stopped: undelivered=%d",
                undelivered,
                extra={"undelivered": undelivered},
            )
            self._log_counters("final")
        finally:
            self._summary_done.set()

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception:
            logger.exception("C2 forwarder loop ended unexpectedly")
        finally:
            self._account_for_leftovers()
            self._ready.set()

    def _account_for_leftovers(self) -> None:
        """Give every accepted item without an outcome one (WR-02).

        A normal stop has drained everything, so this finds nothing. If the loop
        ended some other way, the state is closed first so no further submit is
        accepted, and each remaining item is logged as dropped (shutdown).
        """
        with self._lock:
            if self._state == "running":
                self._state = "stopping"
            leftovers = list(self._unfinished)
        for item in leftovers:
            self._terminal(item, "dropped", 0, None, reason="shutdown")

    async def _main(self) -> None:
        config = self._config
        workers: list[asyncio.Task[None]] = []
        client: httpx2.AsyncClient | None = None
        try:
            self._loop = asyncio.get_running_loop()
            self._stop_event = asyncio.Event()
            # The bound is enforced in submit, so the queues are unbounded.
            self._queues = [asyncio.Queue() for _ in range(config.workers)]
            # No TLS argument on purpose: httpx2 keeps checking certificates.
            client = httpx2.AsyncClient(
                transport=self._transport,
                timeout=httpx2.Timeout(
                    connect=config.connect_timeout_s,
                    read=config.read_timeout_s,
                    write=config.write_timeout_s,
                    pool=config.pool_timeout_s,
                ),
                follow_redirects=False,
                limits=httpx2.Limits(max_connections=config.workers),
            )
            self._client = client
            workers = [
                asyncio.create_task(self._worker(index))
                for index in range(config.workers)
            ]
        except Exception as exc:  # noqa: BLE001 - reported to start()
            self._startup_error = exc
            self._ready.set()
            if client is not None:
                await client.aclose()
            return
        stop_event = self._stop_event
        self._ready.set()
        await stop_event.wait()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        # Whatever no worker took is undelivered; log each exactly once.
        for queue in self._queues:
            while True:
                try:
                    item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                self._terminal(item, "dropped", 0, None, reason="shutdown")
        await client.aclose()

    def _enqueue(self, item: _Item) -> None:
        """Put an accepted item on its shard's queue (runs on the loop thread)."""
        try:
            self._queues[shard_for(item.machine_id, self._config.workers)].put_nowait(
                item
            )
        except Exception:  # noqa: BLE001 - a callback error is only seen by asyncio
            self._terminal(
                item, "gave_up", 0, None, reason="internal_error", exc_info=True
            )

    async def _worker(self, index: int) -> None:
        queue = self._queues[index]
        while True:
            # Cancelled while idle here: nothing was taken, so nothing is logged.
            item = await queue.get()
            progress = _Progress()
            try:
                await self._deliver(item, progress)
            except asyncio.CancelledError:
                # stop() cancelled this delivery. _deliver awaits nothing after
                # _terminal, so this can never be a second outcome for the item.
                self._terminal(
                    item,
                    "dropped",
                    progress.attempts,
                    progress.last_status,
                    reason="shutdown",
                )
                raise
            except Exception:  # noqa: BLE001 - a bug must not kill the worker
                self._terminal(
                    item,
                    "gave_up",
                    progress.attempts,
                    progress.last_status,
                    reason="internal_error",
                    exc_info=True,
                )

    async def _deliver(self, item: _Item, progress: _Progress) -> None:
        """Send one payload, retrying transient failures, until a terminal outcome.

        Attempts and the time budget count from this payload's first attempt, not
        from submit, so a payload queued behind a slow one is not expired unseen.
        Status codes are classified directly (never through an exception-raising
        helper), so a 302 and a 503 stay distinct.
        """
        client = self._client
        if client is None:
            raise RuntimeError("the HTTP client is not running")
        config = self._config
        # httpx limits each operation, not the whole exchange: a C2 that trickles
        # its answer would never trip a read timeout. This is the hard bound for
        # one attempt (WR-01).
        attempt_deadline_s = (
            config.connect_timeout_s
            + config.write_timeout_s
            + config.read_timeout_s
            + config.pool_timeout_s
        )
        started = self._clock()
        while True:
            progress.attempts += 1
            retry_after: float | None = None
            detail: str | None = None
            status: int | str | None = None
            verdict: Literal["delivered", "retry", "rejected"] = "retry"
            try:
                async with (
                    asyncio.timeout(attempt_deadline_s),
                    client.stream(
                        "POST",
                        config.url,
                        content=item.body,
                        headers={
                            "Content-Type": "application/json",
                            "X-Chunk-Id": item.chunk_id,
                        },
                    ) as response,
                ):
                    status = response.status_code
                    verdict = classify(status)
                    if verdict != "delivered":
                        detail = _response_detail(response)
                    if verdict == "retry":
                        retry_after = retry_after_seconds(
                            response.headers.get("Retry-After")
                        )
                    await _discard_body(response)
            except httpx2.InvalidURL:
                # Permanent: every attempt would fail the same way, so give up at
                # once with a short line instead of a traceback per payload.
                self._terminal(
                    item,
                    "gave_up",
                    progress.attempts,
                    "InvalidURL",
                    reason="invalid_url",
                )
                return
            except (TimeoutError, httpx2.RequestError) as exc:
                # RequestError, not only TransportError: a DecodingError from a
                # flaky proxy is transient too (WR-03).
                # A failure after C2's status line arrived does not undo that
                # answer; only a failure before it makes the attempt a retry.
                if status is None:
                    status = (
                        "AttemptTimeout"
                        if isinstance(exc, TimeoutError)
                        else type(exc).__name__
                    )
            progress.last_status = status
            if verdict == "delivered":
                self._terminal(item, "delivered", progress.attempts, status)
                return
            if verdict == "rejected":
                self._terminal(
                    item, "rejected_by_c2", progress.attempts, status, detail=detail
                )
                return
            if progress.attempts >= config.max_attempts:
                self._terminal(
                    item,
                    "gave_up",
                    progress.attempts,
                    status,
                    reason="max_attempts",
                    detail=detail,
                )
                return
            delay = backoff_delay(
                progress.attempts,
                config.backoff_base_s,
                config.backoff_cap_s,
                self._rng(),
            )
            if retry_after is not None:
                delay = max(delay, min(retry_after, config.backoff_cap_s))
            # Never start a sleep that would overshoot the time budget.
            if (self._clock() - started) + delay >= config.max_total_s:
                self._terminal(
                    item,
                    "gave_up",
                    progress.attempts,
                    status,
                    reason="max_total_time",
                    detail=detail,
                )
                return
            with self._lock:
                self._counters["retries"] += 1
            self._maybe_log_stats()
            # DEBUG, so a long outage does not flood the INFO log.
            logger.debug(
                "C2 retry chunk_id=%s attempt=%d status=%s delay_s=%.3f",
                item.chunk_id,
                progress.attempts,
                status,
                delay,
            )
            await self._sleep(delay)

    def _terminal(
        self,
        item: _Item | tuple[str, str],
        outcome: str,
        attempts: int,
        status: int | str | None,
        reason: str | None = None,
        detail: str | None = None,
        accepted: bool = True,
        exc_info: bool = False,
    ) -> None:
        """Count and log the one terminal outcome of a payload (OBS-01).

        This is the only place that logs an outcome. Nothing is awaited after it
        is called, so a cancellation cannot log a second outcome for the item.

        Args:
            item: The queued item, or (chunk_id, machine_id) for a submit-time drop.
            outcome: delivered, rejected_by_c2, gave_up or dropped.
            attempts: HTTP attempts made.
            status: Last HTTP status, exception class name, or None.
            reason: Why the payload gave up or was dropped.
            detail: Already quoted metadata of C2's answer (never its body).
            accepted: False for a drop at submit (the payload was never pending).
            exc_info: Attach the current traceback to the log record.
        """
        if isinstance(item, _Item):
            chunk_id, machine_id = item.chunk_id, item.machine_id
        else:
            chunk_id, machine_id = item
        with self._idle:
            if isinstance(item, _Item):
                already_finished = item.finished
                item.finished = True
                self._unfinished.discard(item)
            else:
                already_finished = False
            if already_finished:
                # Counted once already (a failure followed the outcome): do not
                # count it again or release its slot twice.
                logger.error(
                    "C2 chunk_id=%s machine_id=%s failed after its outcome",
                    chunk_id,
                    machine_id,
                    exc_info=exc_info,
                )
                return
            self._counters[outcome] += 1
            if reason == "shutdown":
                self._shutdown_drops += 1
            if accepted:
                self._pending -= 1
                self._idle.notify_all()
        message = (
            f"C2 outcome={outcome} chunk_id={chunk_id} machine_id={machine_id} "
            f"attempts={attempts} status={'-' if status is None else status}"
        )
        if reason is not None:
            message += f" reason={reason}"
        if detail is not None:
            message += f" detail={detail}"
        logger.log(
            logging.INFO if outcome == "delivered" else logging.ERROR,
            message,
            extra={
                "outcome": outcome,
                "chunk_id": chunk_id,
                "machine_id": machine_id,
                "attempts": attempts,
                "status": status,
                "reason": reason,
            },
            exc_info=exc_info,
        )
        self._maybe_log_stats()

    def _maybe_log_stats(self) -> None:
        """Log the counters when the stats interval has passed since the last line.

        Called at every outcome and every retry, so a long outage still produces
        lines and a quiet system produces none. There is no timer task: an
        interval loop on an injected fake sleep would spin and flood the log.
        """
        with self._lock:
            now = self._clock()
            if now - self._last_stats < self._config.stats_interval_s:
                return
            self._last_stats = now
        self._log_counters("periodic")

    def _log_counters(self, kind: str) -> None:
        """Log all counters in one INFO line; kind is "periodic" or "final"."""
        snapshot = self.counters()
        pairs = " ".join(f"{key}={value}" for key, value in snapshot.items())
        logger.info(
            "C2 counters %s", pairs, extra={"counters": snapshot, "stats": kind}
        )


def _response_detail(response: httpx2.Response) -> str:
    """Describe C2's answer without quoting its body (T-02-14).

    The body can echo the request, so only the content type and the declared
    length are reported, each quoted with ``repr`` and cut to a short length.
    """
    content_type = response.headers.get("content-type", "-")
    length = response.headers.get("content-length", "-")
    return (
        f"content_type={content_type[:RESPONSE_HEADER_MAX_CHARS]!r} "
        f"content_length={length[:RESPONSE_HEADER_MAX_CHARS]!r}"
    )


def _error_summary(exc: Exception) -> str:
    """Describe an exception without quoting the data it was raised for."""
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            parts = [
                f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
                for error in errors(include_input=False, include_url=False)
            ]
        except Exception:  # noqa: BLE001 - best effort, falls back to the name
            parts = []
        if parts:
            return "; ".join(parts)[:RESPONSE_DETAIL_MAX_CHARS]
    return type(exc).__name__
