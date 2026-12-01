"""Delivery of C1's per-machine requests to C2 (skeleton for the failing tests)."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import httpx2

from .c2_client.models import MachineDataRequest


@dataclass(frozen=True, slots=True)
class ForwarderConfig:
    """Settings of the forwarder (skeleton)."""

    url: str


class C2Forwarder:
    """Forwarder skeleton: every method is still to be written."""

    def __init__(
        self,
        config: ForwarderConfig,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
        rng: Callable[[], float] | None = None,
    ):
        self.config = config

    def start(self) -> None:
        """Start the forwarder."""
        raise NotImplementedError

    def submit(self, request: MachineDataRequest) -> bool:
        """Hand one request over."""
        raise NotImplementedError

    def wait_idle(self, timeout: float) -> bool:
        """Wait until nothing is pending."""
        raise NotImplementedError

    def counters(self) -> dict[str, int]:
        """Return the counters."""
        raise NotImplementedError

    def stop(self) -> None:
        """Stop the forwarder."""


def build_forwarder_from_env(
    environ: Mapping[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
    rng: Callable[[], float] | None = None,
) -> C2Forwarder | None:
    """Build a forwarder from the environment (skeleton)."""
    raise NotImplementedError
