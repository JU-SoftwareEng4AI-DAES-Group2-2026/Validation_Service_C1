"""Background sender: POSTs DriftChunks to C2 from a queue, with retries."""

import asyncio
import logging
import random

import httpx

from .c2_schema import DriftChunk
from .db.save_processed_readings import mark_readings_as_delivered

logger = logging.getLogger("uvicorn.error")

# Timeouts, rate limiting and server errors are worth retrying; other 4xx are not.
RETRY_STATUSES = {408, 429} | set(range(500, 600))


class C2Forwarder:
    """Sends chunks to {C2_URL}/api/v1/data in the background.

    Runs one worker task on the app's event loop. The route handler only calls
    submit(), which returns at once and never waits on C2.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        queue_size: int = 1000,
        max_attempts: int = 5,
        backoff_base_s: float = 1.0,
        backoff_cap_s: float = 30.0,
    ) -> None:
        self._client = client
        self._url = f"{base_url.rstrip('/')}/api/v1/data"
        self._queue: asyncio.Queue[DriftChunk] = asyncio.Queue(maxsize=queue_size)
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._backoff_cap_s = backoff_cap_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the worker. Call from the lifespan (inside the running loop)."""
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._worker())

    def submit(self, chunk: DriftChunk) -> None:
        """Queue a chunk. Safe to call from a sync route (FastAPI's threadpool)."""
        if self._loop is None:
            raise RuntimeError("C2Forwarder.submit() called before start()")
        # The route runs in a worker thread; asyncio.Queue is not thread-safe,
        # so the put is handed to the event loop.
        self._loop.call_soon_threadsafe(self._put, chunk)

    def _put(self, chunk: DriftChunk) -> None:
        try:
            self._queue.put_nowait(chunk)
        except asyncio.QueueFull:
            logger.error("C2 dropped chunk_id=%s reason=queue_full", chunk.chunk_id)

    async def stop(self) -> None:
        """Stop the worker; log what was never sent."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        while not self._queue.empty():
            chunk = self._queue.get_nowait()
            logger.error("C2 dropped chunk_id=%s reason=shutdown", chunk.chunk_id)

    async def _worker(self) -> None:
        while True:
            chunk = await self._queue.get()
            try:
                await self._deliver(chunk)
            except asyncio.CancelledError:
                logger.error("C2 dropped chunk_id=%s reason=shutdown", chunk.chunk_id)
                raise
            except Exception:
                # One bad chunk must never kill the worker.
                logger.exception("C2 gave_up chunk_id=%s reason=internal_error", chunk.chunk_id)
            finally:
                self._queue.task_done()

    async def _deliver(self, chunk: DriftChunk) -> None:
        body = chunk.model_dump_json()
        headers = {"Content-Type": "application/json", "X-Chunk-Id": chunk.chunk_id}
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await self._client.post(self._url, content=body, headers=headers)
            except httpx.TransportError as exc:
                status: int | str = type(exc).__name__  # connection error, timeout
            else:
                status = response.status_code
                if response.is_success:
                    logger.info(
                        "C2 delivered chunk_id=%s attempts=%d status=%d",
                        chunk.chunk_id,
                        attempt,
                        status,
                    )
                    try:
                        await asyncio.to_thread(
                            mark_readings_as_delivered,
                            chunk,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to update delivery status for chunk_id=%s",
                            chunk.chunk_id,
                        )
                    return
                if status not in RETRY_STATUSES:
                    # Never log the response body: C2 may echo the readings back.
                    logger.error(
                        "C2 rejected chunk_id=%s attempts=%d status=%d",
                        chunk.chunk_id,
                        attempt,
                        status,
                    )
                    return
            if attempt == self._max_attempts:
                logger.error(
                    "C2 gave_up chunk_id=%s attempts=%d last_status=%s",
                    chunk.chunk_id,
                    attempt,
                    status,
                )
                return
            delay = min(self._backoff_cap_s, self._backoff_base_s * 2 ** (attempt - 1))
            await asyncio.sleep(delay * random.uniform(0.5, 1.0))  # jitter
