# C1: Sensor Quality and Data Validation Service

## What This Is

C1 is the first service in Group 2's predictive-maintenance pipeline (course: Developing AI-enabled Systems, JU). It receives chunks of raw hourly sensor readings from machines M001–M020, validates them, detects and imputes missing values, and passes cleaned data downstream. This milestone adds **F3: forwarding cleaned data for one machine to C2** (the fault-prediction service) using the payload contract agreed with the C2 team.

## Core Value

Every valid chunk C1 accepts reaches C2 as a contract-conformant, cleaned payload per machine — without the ingest caller waiting on C2 and without silently dropping data when C2 has a short outage.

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

### Active

<!-- This milestone: F3 forwarding to C2. -->

- [ ] Build one C2 payload per machine from a cleaned chunk, matching the agreed contract (schema_version, chunk_id, machine_id, model_version, data_drift, readings)
- [ ] Readings carry UTC `Z` timestamps, operating_mode, cleaned (imputed) sensor values, `concept_drift` (bool) and `quality_flags` (list[str])
- [ ] Neutral defaults for not-yet-built detection: `data_drift = {detected: false, sensors: [], since: null}`, `concept_drift: false`
- [ ] Sensors still null after imputation are sent as `null` with a `missing:<sensor>` quality flag
- [ ] `model_version` comes from a single `MODEL_VERSION` constant (reusable by F5 later)
- [ ] Forwarding runs in the background after `POST /v1/chunks` has acknowledged the chunk
- [ ] Failed forwards (connection error, timeout, 5xx) are retried in memory with backoff; outcome is logged
- [ ] C2 URL is configurable via `C2_URL`; forwarding is disabled cleanly when it is unset
- [ ] Tests cover payload building, contract conformance, retry behaviour and the end-to-end path against a stub C2
- [ ] Contract documented in the repo (docs) so C2 can confirm field types

### Out of Scope

- Real drift / corruption detection (M3, M4) — separate milestone; F3 ships with neutral defaults so the contract is fixed now
- Persistent outbox / durability across restarts — user chose in-memory retry; payloads in the retry queue are lost on container restart (accepted limitation, revisit for N5)
- Authentication towards C2 — not required by C2 at this point
- GET quality report (F4), GET model info (F5), monitoring (N7) — later milestones
- Marking imputed values in quality_flags — neutral-defaults decision; only `missing:<sensor>` is flagged for now

## Context

- Brownfield Python 3.12 service: FastAPI + uvicorn, Pydantic v2, Polars; managed with uv; ruff + ty; pytest (76 tests). See `.planning/codebase/`.
- Entry point `src/validation_service_c1/receive_chunks.py`; `api.py` is an empty stub. Business logic currently lives in the route handler (concern: extract into a service module when adding F3).
- `httpx` is already a dependency (currently unused) — natural choice for the C2 client.
- Dataset `predictive_maintenance_data.parquet`: hourly, 2012-01-14 → 2015-01-12; year 3 is the test/replay window. Operating modes in data include `OVERLOAD`, beyond the spec's three.
- Schema accepts naive timestamps; contract requires UTC with `Z` suffix — timestamps must be normalised to UTC on output.
- Team: Group 2, Team 1 (Carl Bonander, Mikael Skaremyr, Neha Sharma, Stefan Zanko). Work is tracked as GitHub issues/stories with weekly journals.

### C2 payload contract (agreed)

```
schema_version: "1.0"
chunk_id:       "{machine_id}-{first timestamp}"
machine_id:     M001..M020
model_version:  e.g. "drift-classifier-v1" (C1 uses MODEL_VERSION constant)
data_drift:
  detected:     bool
  sensors:      list of drifting sensors, [] when none
  since:        timestamp drift first detected, or null
readings: list of
  timestamp:      UTC, e.g. "2013-09-02T14:00:00Z"
  operating_mode: string
  temperature, vibration, pressure, rpm, power: number (cleaned, imputed if missing)
  concept_drift:  bool
  quality_flags:  list[str]
```

## Constraints

- **Tech stack**: Python 3.12, FastAPI, Polars, Pydantic v2, uv — keep consistent with the existing service
- **Deployment**: single container on Azure Web App, single uvicorn worker — background work must run in-process
- **Contract**: payload shape is agreed with C2; changes need C2's sign-off
- **Data**: never use C2/C3 target columns as features (M6); year 3 is test-only (F6)
- **CI**: tests must run in both `build.yml` and the container pipeline without a real C2

## Key Decisions

| Decision | Rationale | Outcome |
|----------|-----------|---------|
| Neutral defaults for drift/flag fields | M3/M4 not built yet; fix the contract now, fill values later | — Pending |
| In-memory retry with backoff for C2 failures | Simplicity over durability for this milestone | — Pending |
| Forward in background after ack | Ingest latency independent of C2 availability | — Pending |
| `concept_drift: bool`, `quality_flags: list[str]` | Simple, extensible flag strings like `missing:temperature` | — Pending |
| Still-null sensors → `null` + `missing:<sensor>` flag | C2 gets every reading and can see gaps explicitly | — Pending |
| `C2_URL` env var, no auth | C2 needs no auth; stub C2 for tests/demo | — Pending |
| Single `MODEL_VERSION` constant | One source of truth, reused by F5 | — Pending |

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
*Last updated: 2026-11-30 after initialization*
