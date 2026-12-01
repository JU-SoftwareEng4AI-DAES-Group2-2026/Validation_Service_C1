## receive_chunks.py

## Running the service

To run with Docker, use `docker compose up --build --wait` from the repository
root and open http://localhost:8000/docs. See the
[Docker guide](../../docs/docker.md) for replay and verification commands.

For local Python development:

Replays year 3 of `predictive_maintenance_data.parquet` to `POST http://localhost:3333/v1/chunks`,
one chunk per machine per day (20 machines per day), with one day every 5 seconds.
The same options always send the same chunks in the same order.

Start the validation service first (it listens on port 3333):

```bash
uvicorn validation_service_c1.receive_chunks:app --app-dir src --port 3333
```

Then run the sender:

```bash
python tools/chunk_sender.py                     # all of year 3
...
```

The sender only prints the status code, so it doesn't show whether imputation worked. To confirm:

Open http://localhost:3333/docs, click POST /v1/chunks, "Try it out", and send the two-record example from before, with "temperature": null on the second record.
The response should show "status": "success", "imputed_per_sensor": {"temperature": 1, ...}, and "temperature_imputed": true in the second record.
Change "operating_mode" to "banana" and confirm you get the 422 with "status": "rejected" and the record_index/field details.

## c2_forwarder.py

Delivers the per-machine requests C1 builds to C2: each one is sent as a JSON
`POST` to `{C2_URL}/api/v1/data` with an `X-Chunk-Id` header. Forwarding is off
unless `C2_URL` is set. The forwarder runs on its own thread, so it never makes
the ingest caller wait for C2. Transient failures (connection errors,
timeouts, 408, 429 and every 5xx) are retried with capped, jittered backoff;
every other 4xx and every 3xx is sent once and logged as `rejected_by_c2`.
C2's response body is never logged, because a 422 from a FastAPI service echoes
the request and with it the sensor readings. A `rejected_by_c2` or `gave_up` line
carries the status and only the content type and declared length of the answer.

On shutdown (`stop()`), every payload that has no outcome yet is logged once as
`dropped reason=shutdown` and counted in the `undelivered` line. Read the
`attempts` field of that line: `attempts=0` means the payload was never sent;
`attempts>=1` means the **outcome is unknown**, because the request may already
have reached C2 and only the answer was cut off. C1 therefore sends the same
`X-Chunk-Id` on every attempt, and C2 has to de-duplicate on it if a chunk is
replayed after a restart. That de-duplication is not yet part of the agreed
contract; confirm it with the C2 team. No drain is done by default
(`C2_SHUTDOWN_DRAIN_S=0`), because Azure gives containers only seconds before
SIGKILL.

Settings come from environment variables, read once when the forwarder is
built:

| Variable | Default | Rule |
|----------|---------|------|
| `C2_URL` | unset (forwarding disabled) | Base URL of C2, `http` or `https`, no query or fragment. Requests go to `{C2_URL}/api/v1/data`. Unset or empty disables forwarding with one log line. |
| `C2_CONNECT_TIMEOUT_S` | `3.0` | Number > 0 and <= 3600, seconds. |
| `C2_READ_TIMEOUT_S` | `10.0` | Number > 0 and <= 3600, seconds. |
| `C2_WRITE_TIMEOUT_S` | `5.0` | Number > 0 and <= 3600, seconds. |
| `C2_POOL_TIMEOUT_S` | `5.0` | Number > 0 and <= 3600, seconds. |
| `C2_MAX_ATTEMPTS` | `10` | Whole number from 1 to 1000. HTTP attempts per payload; 1 means no retry. |
| `C2_MAX_TOTAL_S` | `120.0` | Number > 0 and <= 86400, seconds, counted from the payload's first attempt. |
| `C2_BACKOFF_BASE_S` | `1.0` | Number > 0 and <= 3600, seconds. First backoff ceiling; it doubles each retry. |
| `C2_BACKOFF_CAP_S` | `30.0` | Number > 0 and <= 3600, seconds. Largest backoff; a value below the base is raised to the base. |
| `C2_QUEUE_SIZE` | `1000` | Whole number from 1 to 100000. Payloads accepted and not yet finished. |
| `C2_WORKERS` | `4` | Whole number from 1 to 64. One machine always uses the same worker, so its payloads stay in order. |
| `C2_STATS_INTERVAL_S` | `60.0` | Number > 0 and <= 86400, seconds between counter log lines. |
| `C2_SHUTDOWN_DRAIN_S` | `0.0` | Number from 0 to 600, seconds `stop()` waits for pending payloads (0 = do not wait). |

An invalid number (not a number, `nan`, `inf`, below the minimum or above the
maximum shown in the table, or a fraction where a whole number is needed) falls
back to its default with one WARNING and never stops the service. An invalid `C2_URL` disables forwarding with one ERROR line
that does not repeat the value.
