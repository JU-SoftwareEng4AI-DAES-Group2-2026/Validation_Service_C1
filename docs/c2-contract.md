# C1 -> C2 request contract (C1 side of C2 draft v0.1)

C1 (Sensor Quality and Data Validation Service) forwards cleaned sensor data for
one machine at a time to C2 (fault prediction). This document is C1's side of C2's
draft v0.1. It states what C1 sends, how C1 answers C2's open items, how delivery
behaves and what C1 still needs C2 to confirm.

## Approval status

| Item | Status |
|------|--------|
| Contract draft | C2 draft v0.1, adopted by C1 on 2026-11-30 |
| Handed to C2 | 2026-11-30 via course channel |
| C2 approval | Pending |
| Approved by / date | None yet |

This file is the source of truth for C1's side of the contract. It reaches C2
through the course channel (a shared doc or chat), not as a pull request review.
When C2 answers, the approval is recorded here with the date and the approver.

## Endpoint and headers

- `POST {C2_URL}/api/v1/data`, where `{C2_URL}` is the base URL of C2.
- `Content-Type: application/json`. No authentication.
- One machine per request. A chunk that covers several machines produces one
  request per machine.
- `X-Chunk-Id: {machine_id}-{earliest reading timestamp}`, with the timestamp in
  the same UTC `Z` format as the readings (for example `M001-2014-01-14T10:00:00Z`).
  The value is identical across retries of the same request. It is sent only as a
  header and never appears in the body.

## Request body

The body has two top-level fields, both required and no others:

| Field | Type | Rules |
|-------|------|-------|
| `machine_id` | string | `M001` to `M020`, exact match |
| `sensor_readings` | array | At least one reading, sorted by timestamp |

Each element of `sensor_readings` has these fields, all required and no others:

| Field | Type | Rules |
|-------|------|-------|
| `timestamp` | string | UTC with a `Z` suffix, for example `2014-01-14T10:00:00Z`. Microseconds appear only when non-zero. Naive upstream timestamps are treated as UTC; offsets are converted to UTC. |
| `operating_mode` | string | `NORMAL`, `HIGH_LOAD`, `IDLE` or `OVERLOAD`. `OVERLOAD` is sent unchanged. |
| `temperature`, `vibration`, `pressure`, `rpm`, `power` | number or null | JSON numbers sent as floats exactly as C1 holds them, so whole numbers arrive with a `.0` suffix (`1500.0`) and `rpm` may be fractional because an imputed median can be (for example `1500.5`). Null only for a machine-level null: that machine sent no value for that sensor in any of its readings in the chunk. Readings from other machines never fill it. |
| `flags` | object | See the flag policy below |

## Flag policy

- Vocabulary: `missing_value`, `value_spike`, `sensor_drift`.
- `missing_value` marks a value that C1 imputed and a value that is still missing.
- A sensor value of `null` always comes with `missing_value` in that sensor's flag
  list. C1's request model rejects anything else, so C1 cannot send a bare null.
- `flags` has a key only for sensors that are flagged. Each list is non-empty and
  has no duplicates. A clean reading has `"flags": {}`.
- `value_spike` and `sensor_drift` are part of the vocabulary but C1 never emits
  them until spike detection (M3) and drift detection (M4) exist.

## C1 answers to C2's open items

1. **Missing values.** C1 imputes with the median of the same sensor for the same
   machine and operating mode within the chunk, and falls back to the machine's
   median across all modes.
2. **Flags after imputation.** Imputed values stay flagged `missing_value`.
3. **Spikes.** Spike detection and `value_spike` come with M3, a later milestone.
   Not emitted yet.
4. **Drift.** Drifting values are kept as they are and flagged `sensor_drift` once
   M4 exists. Not emitted yet.
5. **Nulls.** A sensor value is `null` only as a machine-level null: that machine
   has no value for that sensor in any of its readings in the chunk, so there is
   nothing to impute from. Such a value carries `missing_value`.

**Preferred fallback if C2 refuses null.** C1 would withhold that machine's
request for the chunk and log it. A machine-level null means the sensor is missing
from every reading of that machine in the chunk, so dropping the readings and
dropping the request come to the same thing. This fallback is not implemented. It
will be decided after C2 answers question (a).

## Delivery semantics

- **At-least-once.** C1 does not promise exactly-once delivery. A request may reach
  C2 more than once. C2 can deduplicate on `X-Chunk-Id`. C1 assumes that the same
  `X-Chunk-Id` always means the same content.
- **Ingest never waits on C2.** C1 acknowledges a chunk to its caller first and
  forwards afterwards in the background.
- **Retried:** connection errors, timeouts, `408`, `429` and `5xx` (including `500`
  and `503`). Retries use capped exponential backoff with jitter, bounded by a
  maximum number of attempts and a maximum total time. The values are set after C2
  answers question (d).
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

## JSON Schema

The machine-checkable schema is [`c2-contract.schema.json`](c2-contract.schema.json)
(JSON Schema 2020-12). It is generated from C1's request model by
`tools/export_c2_schema.py`; do not edit it by hand. A test fails when the committed
file differs from the model.

The schema expresses `flags` keys with `propertyNames` (2020-12 and OpenAPI 3.1),
and the rule that a null value needs `missing_value` as `if/then` clauses. Two
things are enforced only by C1's request model and not by the schema: non-finite
numbers (`NaN`, `Infinity`) and calendar validity of timestamps (month 13).

## Questions for C2

- **(a)** Null values: may a sensor value be `null` (always with `missing_value`)?
  C1 sends it only as a machine-level null, defined under Request body.
- **(b)** `OVERLOAD`: can C2 add `OVERLOAD` to its `operating_mode` enum? C1 sends
  it unchanged.
- **(c)** Duplicates and ordering: C1 delivers at-least-once and sends
  `X-Chunk-Id`. Will C2 deduplicate on it, and does C2 need per-machine ordering of
  requests?
- **(d)** Outage window: how long can C2 be unavailable, and how long must C1 keep
  retrying? This sets C1's retry limits.

Assumptions C2 should confirm:

- JSON Schema dialect and tooling (A1): C2's tooling understands 2020-12
  `propertyNames`. If C2 uses OpenAPI 3.0, C1 would publish a variant with an
  explicit five-field flags object.
- At least one reading per request (A3): `sensor_readings` is never empty.
- Naive upstream timestamps are treated as UTC (A4).
- Floats such as `1500.0` are accepted where C2's draft example shows `1500` (A5).
- Sub-second timestamps are allowed (A6).

## Examples

The block below is generated by `uv run python tools/export_c2_schema.py` from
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
