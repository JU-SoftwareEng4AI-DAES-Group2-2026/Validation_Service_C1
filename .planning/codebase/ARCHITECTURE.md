---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
<!-- refreshed: 2026-11-30 -->
# Architecture

**Analysis Date:** 2026-11-30

## System Overview

```text
┌──────────────────────────────────────────────────────────────────┐
│                  Callers (C1 ingest clients)                      │
│  tools/chunk_sender.py (replay)   |   any HTTP client / curl      │
└───────────────┬──────────────────────────────────────────────────┘
                │  POST /v1/chunks  {"records": [...]}
                ▼
┌──────────────────────────────────────────────────────────────────┐
│  HTTP API layer (FastAPI + uvicorn)                              │
│  `src/validation_service_c1/receive_chunks.py`                   │
│   - POST /v1/chunks   - GET /health   - exception handler (422)  │
└───────┬───────────────────────────────────────────┬──────────────┘
        │ body parsing / validation                  │ DataFrame build
        ▼                                            ▼
┌───────────────────────────────┐   ┌──────────────────────────────┐
│  Request schema (Pydantic)    │   │  Imputation (M2, Polars)     │
│  `src/.../schema.py`          │   │  `src/.../detect_and_impute.py`│
│   SensorBatch / SensorRecord  │   │   flag_missing -> impute      │
└───────────────────────────────┘   └──────────────────────────────┘

Offline / side path (not wired into the API):
┌──────────────────────────────────────────────────────────────────┐
│  Parquet/CSV ingestion & runtime validation                       │
│  `src/.../data_validation.py` (SensorObservation, read_sensor_*)  │
└──────────────────────────────────────────────────────────────────┘
```

Deployment wraps the API as a single container (`Dockerfile`, target `service`) and an optional replay client container (target `replay`) orchestrated by `compose.yaml`.

## Pattern Overview

**Overall:** Small layered, request-driven HTTP service (single process, stateless per request). It is a pipeline of validate → transform → respond. There is no persistence, no model artifact, and no background worker.

**Key Characteristics:**
- Stateless: each `POST /v1/chunks` is processed independently; imputation uses only the incoming chunk (`detect_and_impute.py` docstring; `compose.yaml` notes no dataset or database is needed).
- Two-stage validation: strict schema validation at the HTTP boundary (`schema.py`, returns 422) before any ML/transform step runs; processing errors are isolated and returned as 500 (`receive_chunks.py`).
- Functional transform core: `detect_and_impute.py` exposes pure functions over `pl.DataFrame` (`detect`, `flag_missing`, `impute`, `detect_and_impute`) with no framework dependency, so it is unit-testable without HTTP.
- Dataframe-first processing: Polars is used for all tabular work; Pydantic is used only for per-record validation at the edge.
- Explicit scope staging: the codebase currently implements M2 (missing-value detection and imputation) and the input side of M1. C2 forwarding (F3), quality reports (F4/M5), model info (F5), and anomaly/drift detection (M3/M4) are specified in `docs/requirements.md` but not implemented (`src/validation_service_c1/api.py` is empty).

## Layers

**HTTP / API layer:**
- Purpose: Expose the service over HTTP, map validation failures to a readable 422, and map processing failures to 500.
- Location: `src/validation_service_c1/receive_chunks.py`
- Contains: FastAPI `app`, route handlers (`receive_chunk`, `health`), `RequestValidationError` handler, `CHUNK_SCHEMA` (Polars dtypes used to build the frame).
- Depends on: `schema.py` (`SensorBatch`), `detect_and_impute.py` (`SENSOR_DATA`, `detect_and_impute`), `fastapi`, `polars`, `uvicorn`.
- Used by: uvicorn (runtime entrypoint), `tests` in `test/validation_service_c1/receive_chunks_test.py`, `tools/docker_smoke_test.py` (via HTTP).

**Schema / boundary validation layer:**
- Purpose: Define and enforce the wire contract for one chunk of sensor records.
- Location: `src/validation_service_c1/schema.py`
- Contains: `SensorRecord` (timestamp, `machine_id`, `operating_mode` as Literal, five nullable float sensors, `extra="forbid"`, `allow_inf_nan=False`), `SensorBatch` (`records: list[SensorRecord]`, min length 1), and an `operating_mode` before-validator that normalises spellings (e.g. `"high load"` -> `"HIGH_LOAD"`, `"normal load"` -> `"NORMAL"`).
- Depends on: `pydantic`.
- Used by: `receive_chunks.py`.

**Transformation / ML (M2) layer:**
- Purpose: Count, flag, and fill missing sensor readings.
- Location: `src/validation_service_c1/detect_and_impute.py`
- Contains: `SENSOR_DATA` (`temperature`, `vibration`, `pressure`, `rpm`, `power`), `MACHINE`/`MODE` column constants, and pure functions `detect`, `flag_missing`, `impute`, `detect_and_impute`, and `load_data`.
- Imputation rule: fill each null with the median of that sensor for the same `machine_id` and `operating_mode` within the chunk; fall back to the machine's median across all modes; remain null only if the machine has no reading for that sensor.
- Depends on: `polars`. No model file, no training.
- Used by: `receive_chunks.py` (`receive_chunk`), tests.

**Runtime data-validation layer (not wired to HTTP):**
- Purpose: Validate whole Parquet/CSV datasets row by row and select approved ML features, excluding label and target columns.
- Location: `src/validation_service_c1/data_validation.py`
- Contains: `SensorObservation` (machine ID pattern `M001`–`M999`, numeric coercion that maps NaN/blank to missing), `read_sensor_parquet`, `read_sensor_csv`, `select_ml_features`, and constants `ML_FEATURE_COLUMNS`, `METADATA_COLUMNS`, `TRAINING_TARGET_COLUMNS`, `EVALUATION_ONLY_COLUMNS`, `EXCLUDED_FEATURE_COLUMNS`.
- Depends on: `polars`, `pydantic`, stdlib `csv`.
- Used by: `test/validation_service_c1/data_validation_test.py` only. Implements requirement M6 (never use C2/C3 targets as features) at the data-layer level.

**Tooling layer (outside the package):**
- Purpose: Replay dataset data into the service and smoke-test the container.
- Location: `tools/chunk_sender.py`, `tools/docker_smoke_test.py`
- Contains: `chunk_sender.py` loads year 3 from `predictive_maintenance_data.parquet`, groups by machine and window, and POSTs `{"records": [...]}` to `/v1/chunks`. `docker_smoke_test.py` checks the running container.
- Depends on: `polars` (sender), stdlib `urllib` (no HTTP client library in the package).
- Used by: `compose.yaml` `chunk-sender` service (profile `demo`), `.github/workflows/container.yml`.

## Data Flow

### Primary Request Path (chunk ingest)

1. Client sends `POST /v1/chunks` with a JSON body (`receive_chunks.py:receive_chunk`).
2. FastAPI parses and validates the body against `SensorBatch`. Each record becomes a `SensorRecord`; `operating_mode` is normalised first (`schema.py:_normalise_operating_mode`).
3. On validation failure, the `RequestValidationError` handler (`receive_chunks.py:validation_error_handler`) returns HTTP 422 with `status: "rejected"`, `stage: "validation"`, and one readable entry per problem. M2 is never called.
4. Valid records are dumped to dicts and built into a Polars DataFrame with `CHUNK_SCHEMA` (forces Float64 on sensor columns so an all-null sensor still works).
5. `detect_and_impute` runs: `flag_missing` adds `<sensor>_imputed` booleans, `impute` fills gaps via per-machine/per-mode medians (`detect_and_impute.py:impute`).
6. On exception, the handler logs via the `uvicorn.error` logger and returns HTTP 500 with `status: "failed"`, `stage: "imputation (M2)"`.
7. On success, the response is built (`receive_chunks.py:receive_chunk`): `imputed_per_sensor` (count of filled values, computed as flag sum minus still-null), `still_null`, `machines`, and the full `records` list as dicts. HTTP 200 is returned implicitly.

### Replay Flow (demo / tests)

1. `tools/chunk_sender.py` reads year 3 of `predictive_maintenance_data.parquet` (`load_year3`), filters by machine/date, and groups into windows (default 24 h).
2. For each window, one POST per machine per window is sent, then the sender sleeps `--interval` seconds (default 5 s per day).
3. The sender prints status codes only; it does not verify imputation.

### Health Flow

1. Docker `HEALTHCHECK` and `compose.yaml` `--wait` call `GET /health`, which returns `{"status": "ok"}` (`receive_chunks.py:health`).

**State Management:**
- None in the service. No database, cache, or in-memory store. All state is per request; the DataFrame is discarded after the response is built.

## Key Abstractions

**`SensorRecord` / `SensorBatch`:**
- Purpose: Wire contract for ingest payloads.
- Examples: `src/validation_service_c1/schema.py`
- Pattern: Pydantic v2 models with `extra="forbid"` and Literal enums; before-validators for normalisation.

**`SensorObservation`:**
- Purpose: Runtime-dataset record model that tolerates extra columns (`extra="ignore"`) and treats missing measurements as valid nulls.
- Examples: `src/validation_service_c1/data_validation.py`
- Pattern: Pydantic model with `model_validate` applied per row; errors re-raised with row or line numbers.

**Imputation pipeline functions:**
- Purpose: Composable Polars transforms, each returning a new DataFrame.
- Examples: `src/validation_service_c1/detect_and_impute.py` (`detect`, `flag_missing`, `impute`, `detect_and_impute`)
- Pattern: Expression-based `with_columns`; `median().over(...)` window expressions with a two-level fallback.

**`CHUNK_SCHEMA`:**
- Purpose: Authoritative Polars dtypes for the chunk frame.
- Examples: `src/validation_service_c1/receive_chunks.py`
- Pattern: Explicit schema to avoid Null dtype inference.

## Entry Points

**HTTP service (production and local):**
- Location: `src/validation_service_c1/receive_chunks.py` (`app`)
- Triggers: `uvicorn validation_service_c1.receive_chunks:app --app-dir src --port 3333` (local, per `src/validation_service_c1/README.md`); `uvicorn validation_service_c1.receive_chunks:app --host 0.0.0.0 --port 8000` (container CMD in `Dockerfile`).
- Responsibilities: Serve `/v1/chunks`, `/health`, `/docs`, `/openapi.json`.

**Direct module run:**
- Location: `src/validation_service_c1/receive_chunks.py` (`if __name__ == "__main__"`) runs uvicorn on `127.0.0.1:3333`.

**Replay client:**
- Location: `tools/chunk_sender.py` (`python tools/chunk_sender.py`; container `ENTRYPOINT`).
- Triggers: manual or `compose --profile demo`.

**Container smoke test:**
- Location: `tools/docker_smoke_test.py`, run via `docker compose exec -T validation-service python tools/docker_smoke_test.py` in CI.

**Stub module:**
- Location: `src/validation_service_c1/api.py` is empty (0 lines). It is not imported anywhere. It is the likely future home of F3–F5 routes, but no code currently lives there.

## Architectural Constraints

- **Threading:** Single uvicorn worker by default (no `--workers` flag set). Route handlers are plain `def` (not `async`), so FastAPI runs them in its threadpool. Polars work is CPU-bound inside those threads.
- **Global state:** Module-level `app = FastAPI(...)` and `CHUNK_SCHEMA` / `SENSOR_DATA` constants in `receive_chunks.py` and `detect_and_impute.py`. These are read-only; no mutable shared state.
- **Circular imports:** None detected. Dependency direction is `receive_chunks` -> `schema`, `receive_chunks` -> `detect_and_impute`. `data_validation.py` and `detect_and_impute.py` do not import each other.
- **Container user:** Runtime image runs as non-root `app` (uid 10001); the dataset is only copied into the `replay` target, not the `service` image (`Dockerfile`).
- **Port contract:** Container listens on 8000; host port via `C1_PORT` (default 8000). Local dev uses 3333 (`receive_chunks.py` `__main__`, `tools/chunk_sender.py` default URL).
- **Python version:** `>=3.12` (`pyproject.toml`, `.python-version`).
- **Inconsistency to be aware of:** `detect_and_impute.load_data` reads an `.xlsx` workbook and its `__main__` block points to `predictive_maintenance_data.xlsx`, but the repository ships `predictive_maintenance_data.parquet`. This helper is not used by the service path.

## Anti-Patterns

### Validation logic duplicated between request schema and runtime dataset validator

**What happens:** `schema.py:SensorRecord` and `data_validation.py:SensorObservation` both define the machine, operating-mode, and sensor fields, with different rules (`SensorRecord` requires non-empty `machine_id` and rejects extra fields; `SensorObservation` enforces the `M001`–`M999` pattern and accepts NaN as missing).
**Why it's wrong:** The two contracts can drift. A chunk accepted by one may be rejected by the other, and the operating-mode normalisation exists only in `schema.py`.
**Do this instead:** Put shared field types (sensor coercion, operating-mode normalisation, machine-ID pattern) in one module and import them from both `schema.py` and `data_validation.py`.

### Hard-coded column lists in multiple places

**What happens:** The sensor list is defined in `detect_and_impute.py:SENSOR_DATA`, the Polars schema in `receive_chunks.py:CHUNK_SCHEMA` derives from it, but `data_validation.py` repeats the same names in `ML_FEATURE_COLUMNS` and `chunk_sender.py` has its own `COLUMNS`.
**Why it's wrong:** Adding a sensor requires edits in at least four places.
**Do this instead:** Derive lists from `SENSOR_DATA` or a single constants module; import them rather than retyping.

### Business logic in the route handler

**What happens:** `receive_chunks.py:receive_chunk` builds the DataFrame, calls M2, computes response statistics (`imputed_per_sensor`, `still_null`), and shapes the JSON.
**Why it's wrong:** Response shaping and frame construction are mixed with request handling, which makes it harder to add F3–F5 endpoints or reuse the logic from the replay tool or a scheduler.
**Do this instead:** Move frame construction and summary computation into a service function (e.g. `src/validation_service_c1/service.py`) and keep the route handler to parse, call, and return.

## Error Handling

**Strategy:** Fail closed at the boundary, fail loudly inside processing. Invalid input never reaches M2; processing exceptions are logged with a traceback and returned as structured 500 responses.

**Patterns:**
- Pydantic `ValidationError` -> custom `RequestValidationError` handler -> 422 with per-field messages (`receive_chunks.py`).
- Any exception in the M2 block -> `logger.exception` -> `HTTPException(500, detail={...})` (`receive_chunks.py`).
- Dataset readers raise `ValueError` with row or line numbers and never drop rows silently (`data_validation.py`).
- Missing values are not errors; they are imputed, and anything still null after imputation is reported in `still_null`.

## Cross-Cutting Concerns

**Logging:** Standard library `logging` via the `uvicorn.error` logger (`receive_chunks.py`). No structured logging, no metrics. Monitoring (N7) is not implemented.

**Validation:** Two layers: Pydantic at the HTTP boundary (`schema.py`) and per-row Pydantic in the dataset reader (`data_validation.py`).

**Authentication:** None. The API is open on the configured port. Acceptable for the current scope, but no authentication, rate limiting, or TLS is configured in the repository.

**Configuration:** Port via `C1_PORT` in `compose.yaml` and `.env`; no application settings module. Deployment config in `main.tf` (Azure Web App, `WEBSITES_PORT`).

---

*Architecture analysis: 2026-11-30*
