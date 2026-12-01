# C1 -> C2 request contract v2 (C1 side of C2's revised format)

C1 (Sensor Quality and Data Validation Service) forwards cleaned sensor data for
one machine per request to C2 (anomaly detection). This document is C1's side of
C2's revised format of 2026-12-01. It replaces C1's doc for C2 draft v0.1
(2026-11-30). It states what C1 sends, how delivery behaves, which values are
placeholders and what C1 still needs C2 to confirm.

## Approval status

| Item | Status |
|------|--------|
| Contract version | v2, C2's revised format of 2026-12-01, schema_version 1.0, adopted by C1 on 2026-12-01 |
| Supersedes | C2 draft v0.1, handed to C2 on 2026-11-30 |
| Handed to C2 | Not yet |
| C2 approval | Pending |
| Approved by / date | None yet |

When C2 answers, the date and the approver are recorded here. This file reaches C2
through the course channel (a shared doc or chat), not as a pull request review.

## Endpoint and headers

- `POST {C2_URL}/api/v1/data`, where `{C2_URL}` is the base URL of C2. The path is
  unchanged from v0.1.
- `Content-Type: application/json`. No authentication.
- One machine per request. A chunk that covers several machines produces one
  request per machine.
- C1 does not split a chunk by calendar day. The upstream usually sends one
  machine-day per chunk, so C2 typically receives one request per machine per day.
- `X-Chunk-Id` is an optional header with the same value as the body `chunk_id`
  (for example `M001-2014-01-14T10:00:00Z`). C1 sends it while C2 wants it.

## OpenAPI spec and generated models

The machine-checkable contract is [docs/c2-openapi.yaml](c2-openapi.yaml)
(OpenAPI 3.1, JSON Schema 2020-12). C1 wrote it from C2's message. C1's Pydantic
models are generated from it with datamodel-code-generator, and a CI test
(`uv run python -m datamodel_code_generator --check`) fails when the models drift
from the spec. The spec replaces the separate JSON Schema file of v0.1.

The spec states these rules as `if`/`then` clauses:

- A null sensor value carries exactly one `left_missing` flag for that sensor, and
  no `imputed` flag.
- A present sensor value never carries a `left_missing` flag.
- `unusual_operating_condition` is null when the reading has at least one quality
  flag, and a boolean otherwise.
- `original_value` is null for `missing_value` flags.
- `data_drift.sensors` is empty when `detected` is false, and has at least one
  sensor and a `since` string when `detected` is true.

These rules are enforced only by C1's models, not by the spec:

- Non-finite numbers (`NaN`, `Infinity`).
- Calendar validity of timestamps (month 13).
- Calendar validity of `data_drift.since`.
- At most one flag per sensor and issue.
- Readings strictly ascending by instant, with no duplicate timestamps.
- `chunk_id` equal to `machine_id`, a hyphen and the first reading's timestamp.

## Request body

The body has these six fields, all required and no others:

| Field | Type | Rules |
|-------|------|-------|
| `schema_version` | string | `1.0` |
| `chunk_id` | string | `{machine_id}-{earliest reading timestamp}`, with the timestamp in the readings' UTC `Z` format (for example `M001-2014-01-14T10:00:00Z`). Identical across rebuilds and retries of the same chunk. |
| `machine_id` | string | `M001` to `M020`, exact match |
| `model_version` | string | `c1-unusual-condition` (a placeholder, see below) |
| `data_drift` | object | `detected`, `sensors`, `since` (a placeholder, see below) |
| `readings` | array | At least one reading, sorted by timestamp |

## Readings

Each element of `readings` has these fields, all required and no others:

| Field | Type | Rules |
|-------|------|-------|
| `timestamp` | string | UTC with a `Z` suffix, for example `2014-01-14T10:00:00Z`. Microseconds appear only when non-zero. Naive upstream timestamps are treated as UTC; offsets are converted to UTC. |
| `operating_mode` | string | `NORMAL`, `HIGH_LOAD`, `IDLE` or `OVERLOAD`. `OVERLOAD` is sent unchanged. |
| `temperature`, `vibration`, `pressure`, `rpm`, `power` | number or null | JSON numbers sent as floats exactly as C1 holds them, so whole numbers arrive with a `.0` suffix (`1500.0`) and `rpm` may be fractional because an imputed median can be (for example `1500.5`). Null only for a machine-level null: that machine sent no value for that sensor in any of its readings in the chunk. Readings from other machines never fill it. |
| `unusual_operating_condition` | boolean or null | A placeholder, see below. |
| `quality_flags` | array | See below. `[]` for a clean reading. |

## Quality flags

Each element of `quality_flags` has four fields, all required and no others:
`sensor`, `issue`, `action` and `original_value`.

- `sensor` is one of `temperature`, `vibration`, `pressure`, `rpm`, `power`.
- `issue` is only `missing_value` until spike and drift detection exist.
- `action` is `imputed` when the value is C1's imputed number, and `left_missing`
  when the value is null because the machine sent no value for that sensor
  anywhere in the chunk.
- `original_value` is null for `missing_value` flags.
- There is at most one flag per sensor and issue.
- Flags in a reading follow the order temperature, vibration, pressure, rpm, power.
- A clean reading has `"quality_flags": []`.

## Placeholders until detectors exist

C1 has no anomaly detector and no drift detector yet. Three fields therefore carry
fixed placeholder values:

- `unusual_operating_condition` is `false` for a reading without quality flags and
  `null` for a flagged reading.
- `data_drift` is always `{"detected": false, "sensors": [], "since": null}`.
- `model_version` is the constant `c1-unusual-condition` (taken from C2's example),
  and `schema_version` is `1.0`.

These are placeholders, not detector output. C2 should not read `false` as a model
verdict. Real detection comes in a later phase, and C1 will announce it before the
values change.

## Imputation

C1 fills a missing sensor value with the median of the same sensor for the same
machine and operating mode within the chunk. If that machine has no value for the
sensor in that mode, C1 falls back to the machine's median across all modes. Other
machines never fill a gap. The filled value is flagged `missing_value` with action
`imputed`.

A machine-level null is a sensor for which that machine has no value in any of its
readings in the chunk, so there is nothing to impute from. It is sent as `null`
with a `missing_value` flag with action `left_missing`.

**Preferred fallback if C2 refuses null.** C1 would withhold that machine's request
for the chunk and log it. A machine-level null means the sensor is missing from
every reading of that machine in the chunk, so dropping the readings and dropping
the request come to the same thing. This fallback is not implemented. It will be
decided after C2 answers question (a).

## Delivery semantics

This describes how C1's forwarder will behave. The forwarder is still being built,
so none of this is running yet.

- **At-least-once.** C1 does not promise exactly-once delivery. A request may reach
  C2 more than once. C2 can deduplicate on the body `chunk_id`. C1 assumes that the
  same `chunk_id` always means the same content.
- **Ingest never waits on C2.** C1 acknowledges a chunk to its caller first and
  forwards afterwards in the background.
- **Retried:** connection errors, timeouts, `408`, `429` and `5xx` (including `500`
  and `503`). Retries use capped exponential backoff with jitter, bounded by a
  maximum number of attempts and a maximum total time. The values are set after C2
  answers question (h).
- **Not retried, logged:** every other `4xx` (including `400` and `422`) and any
  `3xx`.
- **Ordering.** Requests for one machine are delivered in submission order.
- **In-memory queue.** The queue is bounded and held in memory. When it is full, a
  request is dropped and logged. Queued requests are lost if C1 restarts. There is
  no restart-durable delivery.

C2's documented responses, and what C1 does with each:

| Response | Body | C1 behaviour |
|----------|------|--------------|
| `200` | `{status, machine_id, received_readings, message}` | Delivered |
| `400` | `{error, detail}` | Not retried, logged |
| `422` | `{error, detail}` | Not retried, logged |
| `500` | `{error, detail}` | Retried |
| `503` | `{error, detail}` | Retried |

## Questions for C2

- **(a)** Null values: may a sensor value be `null` with a `left_missing` flag?
  C1 sends it only as a machine-level null, defined under Imputation.
- **(b)** Flag vocabularies: are `missing_value` (the only issue) and `imputed` /
  `left_missing` (the only actions) acceptable as closed vocabularies for now, and
  is `original_value` null for `missing_value` flags acceptable?
- **(c)** `unusual_operating_condition`: is null acceptable when the reading has a
  quality flag, with a boolean otherwise?
- **(d)** `data_drift`: is the empty form `{"detected": false, "sensors": [],
  "since": null}` acceptable, in particular `since` null when nothing is detected?
- **(e)** `X-Chunk-Id`: is the header still wanted now that `chunk_id` is in the
  body? The path stays `/api/v1/data`.
- **(f)** `OVERLOAD`: can C2 accept `OVERLOAD` as an `operating_mode`? C1 sends it
  unchanged.
- **(g)** Duplicates and ordering: C1 delivers at-least-once. Will C2 deduplicate
  on `chunk_id`, and does C2 need per-machine ordering of requests? C1 assumes the
  same `chunk_id` always means the same content.
- **(h)** Outage window: how long can C2 be unavailable, and how long must C1 keep
  retrying? This sets C1's retry limits.

Assumptions C2 should confirm:

- The response bodies are unchanged from v0.1 (the table under Delivery semantics).
- C2 accepts the OpenAPI YAML instead of a bare JSON Schema file.
- Floats such as `1500.0` are accepted where C2's example shows `1500`.
- Sub-second timestamps are allowed.
- Naive upstream timestamps are treated as UTC.
- At least one reading per request: `readings` is never empty.

## Examples

The block below is generated by `uv run python tools/export_c2_contract.py` from
`tools/c2_examples.py` and must not be edited by hand.

<!-- c2-examples:start -->
**Example 1: M001**

```http
POST {C2_URL}/api/v1/data
Content-Type: application/json
X-Chunk-Id: M001-2014-01-14T10:00:00Z
```

```json
{
  "schema_version": "1.0",
  "chunk_id": "M001-2014-01-14T10:00:00Z",
  "machine_id": "M001",
  "model_version": "c1-unusual-condition",
  "data_drift": {
    "detected": false,
    "sensors": [],
    "since": null
  },
  "readings": [
    {
      "timestamp": "2014-01-14T10:00:00Z",
      "operating_mode": "NORMAL",
      "temperature": null,
      "vibration": 2.1,
      "pressure": 98.5,
      "rpm": 1500.0,
      "power": 230.0,
      "unusual_operating_condition": null,
      "quality_flags": [
        {
          "sensor": "temperature",
          "issue": "missing_value",
          "action": "left_missing",
          "original_value": null
        }
      ]
    },
    {
      "timestamp": "2014-01-14T11:00:00Z",
      "operating_mode": "NORMAL",
      "temperature": null,
      "vibration": 2.2,
      "pressure": 98.7,
      "rpm": 1501.0,
      "power": 231.5,
      "unusual_operating_condition": null,
      "quality_flags": [
        {
          "sensor": "temperature",
          "issue": "missing_value",
          "action": "left_missing",
          "original_value": null
        }
      ]
    },
    {
      "timestamp": "2014-01-14T12:00:00Z",
      "operating_mode": "NORMAL",
      "temperature": null,
      "vibration": 2.3,
      "pressure": 98.9,
      "rpm": 1500.5,
      "power": 232.0,
      "unusual_operating_condition": null,
      "quality_flags": [
        {
          "sensor": "temperature",
          "issue": "missing_value",
          "action": "left_missing",
          "original_value": null
        },
        {
          "sensor": "rpm",
          "issue": "missing_value",
          "action": "imputed",
          "original_value": null
        }
      ]
    }
  ]
}
```

**Example 2: M002**

```http
POST {C2_URL}/api/v1/data
Content-Type: application/json
X-Chunk-Id: M002-2014-01-14T10:00:00Z
```

```json
{
  "schema_version": "1.0",
  "chunk_id": "M002-2014-01-14T10:00:00Z",
  "machine_id": "M002",
  "model_version": "c1-unusual-condition",
  "data_drift": {
    "detected": false,
    "sensors": [],
    "since": null
  },
  "readings": [
    {
      "timestamp": "2014-01-14T10:00:00Z",
      "operating_mode": "OVERLOAD",
      "temperature": 71.4,
      "vibration": 5.8,
      "pressure": 101.2,
      "rpm": 1890.0,
      "power": 310.5,
      "unusual_operating_condition": false,
      "quality_flags": []
    }
  ]
}
```
<!-- c2-examples:end -->
