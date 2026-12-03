# C1: Sensor Quality and Data Validation Service

## What This Is

C1 is the first service in Group 2's predictive-maintenance pipeline (course: Developing AI-enabled Systems, JU). It receives chunks of raw hourly sensor readings from machines M001–M020, validates them, detects and imputes missing values, and passes cleaned data downstream. This milestone adds **F3: forwarding cleaned data for one machine to C2** (the failure-prediction service) using C2's API contract, revised v2 format of 2026-12-01 (`POST /api/v1/data`).

## Core Value

Every valid chunk C1 accepts reaches C2 as a contract-conformant, cleaned request per machine — without the ingest caller waiting on C2 and without silently dropping data when C2 has a short outage.

## Requirements

### Validated

<!-- Inferred from the existing codebase (.planning/codebase/, mapped 2026-11-30). -->

- ✓ `POST /v1/chunks` accepts a JSON batch of sensor records (F1) — existing
- ✓ Strict Pydantic schema validation with readable 422 responses; invalid input never reaches processing (F2 partial, M1 partial) — existing
- ✓ Missing-value detection and imputation: per-machine/per-operating-mode median within the chunk, fallback to per-machine median, `<sensor>_imputed` flags, `still_null` reporting (M2) — existing
- ✓ `GET /health` liveness endpoint — existing
- ✓ Docker image (`service`, `replay`, `test` targets), `compose.yaml` with demo replay profile — existing (N1)
- ✓ CI build/test/container pipeline and Azure Web App deploy via Terraform — existing (N2 partial)
- ✓ Dataset validator that excludes C2/C3 target columns from features (M6, not wired into the API) — existing
- ✓ Year-3 replay tool `tools/chunk_sender.py` — existing
- ✓ Build one C2 request per machine from a cleaned chunk: `{machine_id, sensor_readings[]}` exactly as in C2's draft v0.1 — Phase 1
- ✓ Each reading carries a UTC `Z` timestamp, operating_mode, the five cleaned sensor values and a per-sensor `flags` object — Phase 1
- ✓ Imputed sensor values are flagged `missing_value` in `flags.<sensor>`; `flags` is `{}` when nothing is flagged — Phase 1
- ✓ Sensors still null after imputation are sent as `null` with a `missing_value` flag (needs C2 to accept null — their open question 5) — Phase 1
- ✓ C1's answers to C2's open items (imputation method, flag policy, nulls, drift handling) documented in the repo for C2 to approve — Phase 1
- ✓ Connection errors, timeouts, 5xx (incl. 503), 408 and 429 are retried in memory with capped, jittered backoff; other 4xx/3xx are not retried; exactly one outcome log line per payload (forwarder module, wired into ingest in Phase 3) — Phase 2
- ✓ C2 base URL is configurable via `C2_URL` (requests go to `{C2_URL}/api/v1/data`); forwarding is disabled cleanly when unset — Phase 2
- ✓ Per-machine ordering, a global bounded backlog that drops with an ERROR instead of blocking, clean shutdown with every undelivered payload logged once, periodic and final counters — Phase 2

### Active

<!-- This milestone: F3 forwarding to C2, per C2's draft contract v0.1 (POST /api/v1/data). -->

- [ ] Forwarding runs in the background after `POST /v1/chunks` has acknowledged the chunk
- [ ] Tests cover retry behaviour and the end-to-end path against a stub C2 (request building and contract conformance done in Phase 1)
- [ ] Ingest rejects booleans as sensor values and numeric/epoch timestamps (Phase 1 review WR-01: currently coerced and forwarded unflagged)
- [ ] Resends of a corrected or longer chunk must not be dropped by C2 duplicate detection on the same `X-Chunk-Id` (deferred from Phase 1 review)

### Out of Scope

- Real anomaly and drift detection (M3, M4) — separate milestone; `unusual_operating_condition` and `data_drift` carry documented placeholder values (false/null and an empty drift object) until then, and no spike/drift issues are emitted
- Persistent outbox / durability across restarts — user chose in-memory retry; queued requests are lost on container restart (accepted limitation, revisit for N5)
- Authentication towards C2 — not required by C2
- GET quality report (F4), GET model info (F5), monitoring (N7) — later milestones

## Context

- Brownfield Python 3.12 service: FastAPI + uvicorn, Pydantic v2, Polars; managed with uv; ruff + ty; pytest (305 tests after Phase 1). See `.planning/codebase/`.
- Entry point `../src/validation_service_c1/api.py` (thin route); processing in `service.py` (`process_chunk`), C2 payload builder and schema in `c2_contract.py` (Phase 1). `api.py` removed.
- `httpx` is already a dependency (currently unused) — natural choice for the C2 client.
- Dataset `predictive_maintenance_data.parquet`: hourly, 2012-01-14 → 2015-01-12; year 3 is the test/replay window. Operating modes in data include `OVERLOAD`, beyond the spec's three.
- Schema accepts naive timestamps; contract requires UTC with `Z` suffix — timestamps must be normalised to UTC on output.
- Team: Group 2, Team 1 (Carl Bonander, Mikael Skaremyr, Neha Sharma, Stefan Zanko). Work is tracked as GitHub issues/stories with weekly journals.

### C2 API contract (v2, C2 revised format 2026-12-01, pending C2 approval)

`POST {C2_URL}/api/v1/data`, `Content-Type: application/json`, one machine per request, optional `X-Chunk-Id` header (same value as the body `chunk_id`).

- Body (all required): `schema_version` ("1.0"), `chunk_id` (`{machine_id}-{first reading timestamp}`), `machine_id`, `model_version` ("c1-unusual-condition"), `data_drift` (`detected`, `sensors`, `since`), `readings[]`.
- Reading (all required): `timestamp` (UTC `Z`), `operating_mode`, the five sensor values (number or null), `unusual_operating_condition` (boolean or null), `quality_flags[]`.
- Quality flag: `sensor`, `issue` (`missing_value` only for now), `action` (`imputed` or `left_missing`), `original_value` (null for `missing_value`). A null sensor value (machine-level null) carries `left_missing`; an imputed value carries `imputed`; a clean reading has `[]`.
- Placeholders until detectors exist: `unusual_operating_condition` is false for unflagged and null for flagged readings; `data_drift` is always `{"detected": false, "sensors": [], "since": null}`; `model_version` is a constant.
- Responses: `200` `{status, machine_id, received_readings, message}`; errors `400` (malformed), `422` (validation), `500`, `503`, body `{error, detail}`.
- `docs/c2-openapi.yaml` is the machine-checkable spec and the source of the generated Pydantic models; `docs/c2-contract.md` is C1's side of the contract with the questions for C2.

## Constraints

- **Tech stack**: Python 3.12, FastAPI, Polars, Pydantic v2, uv — keep consistent with the existing service
- **Deployment**: single container on Azure Web App, single uvicorn worker — background work must run in-process
- **Contract**: request shape follows C2's revised v2 format (2026-12-01); changes need C2's sign-off
- **Data**: never use C2/C3 target columns as features (M6); year 3 is test-only (F6)
- **CI**: tests must run in both `build.yml` and the container pipeline without a real C2

## Key Decisions

| Decision | Rationale | Outcome |
|----------|-----------|---------|
| Adopt C2's draft v0.1 contract (`/api/v1/data`, `sensor_readings`, per-sensor `flags`) | C2 owns the endpoint; supersedes the earlier C1-side contract sketch | Superseded by v2 (Phase 01.1) |
| Flag imputed values `missing_value` | C2 can tell real from imputed readings | — Pending |
| Still-null sensors → `null` + `missing_value` | Nothing is dropped; requires C2 to allow null | — Pending |
| `value_spike` / `sensor_drift` not emitted yet | M3/M4 not built; no fabricated flags | — Pending |
| In-memory retry with backoff; retry 5xx/429/network, not 400/422 | Simplicity over durability; C2's error table separates client and server faults | ✓ Phase 2 (hand-rolled loop with injected sleep/clock/rng instead of tenacity) |
| Forwarder config from env with stdlib fail-soft parsing (no pydantic-settings) | No new dependency; invalid values fall back to defaults with one WARNING | ✓ Phase 2 |
| Forwarder logs a truncated C2 error body on non-2xx | Diagnostics for rejected payloads | ✓ Revised in Phase 2 review fix: only content type and length are logged (a FastAPI-style 422 echoed readings) |
| Forward in background after ack | Ingest latency independent of C2 availability | — Pending |
| `C2_URL` = base URL, fixed path `/api/v1/data`, no auth | C2 asks for configurable service URLs | — Pending |
| Optional `X-Chunk-Id` header (`{machine_id}-{first ts}`) | Correlation/duplicate detection without changing C2's body | ✓ Built in Phase 1; content-hash variant reverted by user decision 2026-11-30, resend collision deferred to Phase 2 |
| Inbound `machine_id` restricted to M001–M020; one UTC instant per machine per chunk | Matches the fleet and C2's id space; duplicates rejected with 422 | ✓ Phase 1 |
| Contract doc examples generated from code and staleness-checked in CI (`tools/export_c2_contract.py --check` for the doc examples, `python -m datamodel_code_generator --check` for the models generated from `docs/c2-openapi.yaml`) | Doc cannot drift from code | ✓ Phase 1; tool renamed to `tools/export_c2_contract.py` and the v0.1 JSON Schema replaced by `docs/c2-openapi.yaml` in Phase 01.1 |
| Spec-first contract: hand-written OpenAPI 3.1 spec, Pydantic v2 models generated with datamodel-code-generator, staleness test in CI | The spec is the machine-checkable contract C2 can read; models cannot drift from it | — Pending |
| Placeholder `unusual_operating_condition` (false/null) and empty `data_drift` until detectors exist | Detectors are deferred (M3/M4); C2 gets a complete, honest payload | — Pending |
| Machine-level null sent as null with action `left_missing` (proposed to C2) | Nothing is dropped and C2 can tell it from an imputed value | — Pending |

## Evolution

This document evolves at phase transitions and milestone boundaries.

**After each phase transition** (via `/gsd-transition`):
1. Requirements invalidated? → Move to Out of Scope with reason
2. Requirements validated? → Move to Validated with phase reference
3. New requirements emerged? → Add to Active
4. Decisions to log? → Add to Key Decisions
5. "What This Is" still accurate? → Update if drifted

**After each milestone** (via `/gsd-complete-milestone`):
1. Full review of all sections
2. Core Value check — still the right priority?
3. Audit Out of Scope — reasons still valid?
4. Update Context with current state

---
*Last updated: 2026-12-01 after Phase 2*
