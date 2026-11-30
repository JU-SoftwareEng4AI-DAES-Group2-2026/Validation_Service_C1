---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# Codebase Structure

**Analysis Date:** 2026-11-30

## Directory Layout

```
[repo root]/
├── src/
│   └── validation_service_c1/      # Installable Python package (the service)
│       ├── receive_chunks.py       # FastAPI app: /v1/chunks, /health, 422 handler
│       ├── schema.py               # Pydantic request models (SensorRecord, SensorBatch)
│       ├── detect_and_impute.py    # M2: flag and impute missing sensor values (Polars)
│       ├── data_validation.py      # Runtime Parquet/CSV validation, feature selection (not wired to HTTP)
│       ├── api.py                  # Empty placeholder for future routes (F3-F5)
│       ├── __init__.py             # Package marker with a hello() stub
│       ├── py.typed                # PEP 561 typing marker
│       └── README.md               # Package-level run instructions
├── test/
│   ├── validation_service_c1/      # Tests for the src package (mirrors module names)
│   │   ├── receive_chunks_test.py
│   │   ├── detect_and_impute_test.py
│   │   ├── data_validation_test.py
│   │   └── test_schemas.py
│   └── tools/
│       └── chunk_sender_test.py    # Tests for tools/chunk_sender.py
├── tools/                          # Operational scripts, outside the package
│   ├── chunk_sender.py             # Replays year 3 of the dataset to the API
│   ├── docker_smoke_test.py        # Container smoke test (copied into runtime image)
│   └── README.md
├── docs/
│   ├── docker.md                   # Docker deployment and verification guide
│   └── requirements.md             # Functional/non-functional requirement IDs (F1-F6, M1-M6, N1-N9)
├── journals/                       # Per-team-member project journals (markdown)
│   ├── carl_bonander.md
│   ├── mikael_skaremyr.md
│   ├── neha_sharma.md
│   └── stefan_zanko.md
├── .github/workflows/              # CI: build.yml (tests), container.yml, codeql.yml, typecheck.yml, deploy.yml
├── .planning/codebase/             # Generated codebase maps (this document lives here)
├── predictive_maintenance_data.parquet  # Dataset (~26 MB, Git LFS, read by tools and replay image only)
├── Project_description.pdf         # Assignment description
├── Dockerfile                      # Multi-stage: builder, test, runtime, replay, service
├── compose.yaml                    # validation-service + optional chunk-sender (profile demo)
├── main.tf                         # Azure infrastructure (Web App)
├── pyproject.toml                  # Project metadata, dependencies, dev group (uv_build backend)
├── uv.lock                         # Locked dependency graph (do not edit by hand)
├── .python-version                 # Python pin (3.12)
├── flake.nix / flake.lock          # Nix dev shell
├── .envrc                          # direnv hook for the Nix shell
├── .pre-commit-config.yaml         # Pre-commit hooks (ruff, ty, etc.)
├── .dockerignore / .gitignore / .gitattributes
└── README.md                       # Project overview and Docker quickstart
```

## Directory Purposes

**`src/validation_service_c1/`:**
- Purpose: The only deployable code. Everything under `src/` is packaged by `uv_build` and installed into the image at `/app/.venv`.
- Contains: One module per concern: HTTP (`receive_chunks.py`), boundary schema (`schema.py`), transform (`detect_and_impute.py`), dataset validation (`data_validation.py`).
- Key files: `receive_chunks.py` (app entry), `schema.py` (wire contract), `detect_and_impute.py` (M2 logic).

**`test/`:**
- Purpose: pytest suite. Run by `uv run pytest test` in `.github/workflows/build.yml` and inside the Docker `test` target.
- Contains: Subfolders mirror the source package (`test/validation_service_c1/`) and tools (`test/tools/`).
- Key files: `test/validation_service_c1/receive_chunks_test.py` (API tests via FastAPI test client).
- Note: Files end in `_test.py`, except `test_schemas.py`. Pytest collection must match this (check `pyproject.toml`; no `[tool.pytest]` section is defined, so default discovery applies and `*_test.py` files are only collected if configured or passed explicitly).

**`tools/`:**
- Purpose: Scripts that run against the service but are not part of the package.
- Contains: `chunk_sender.py` (CLI replay with `--url`, `--machines`, `--start`, `--end`, `--days`, `--chunk-hours`, `--interval`, `--dry-run`), `docker_smoke_test.py`.
- Key files: `tools/chunk_sender.py`.

**`docs/`:**
- Purpose: Human-facing documentation beyond the README.
- Contains: Requirement tables and Docker runbook.

**`journals/`:**
- Purpose: Individual team member notes. Not consumed by code.

**`.github/workflows/`:**
- Purpose: CI/CD. `build.yml` runs tests; `container.yml` builds, starts with Compose, runs the smoke test, replays one day, and pushes to GHCR; `typecheck.yml` and `codeql.yml` run static analysis; `deploy.yml` deploys to Azure Web App.

**`.planning/`:**
- Purpose: GSD planning artifacts. `.planning/codebase/` holds these analysis documents.
- Generated: Yes (by the mapper agents). Committed: depends on project policy.

## Key File Locations

**Entry Points:**
- `src/validation_service_c1/receive_chunks.py`: FastAPI `app`; ASGI entry for uvicorn.
- `tools/chunk_sender.py`: CLI replay client (`main` function, container ENTRYPOINT in `replay` target).
- `tools/docker_smoke_test.py`: CI smoke test.

**Configuration:**
- `pyproject.toml`: project metadata, runtime deps (`fastapi[standard]`, `polars`, `pydantic`, `uvicorn`, `fastexcel`, `httpx`, `httpx2`, `numpy`), dev group (`pytest`, `ruff`, `ty`, `prek`).
- `compose.yaml`: service definitions, `C1_PORT` port mapping, demo profile.
- `Dockerfile`: build stages and runtime user.
- `main.tf`: Azure infrastructure.
- `.python-version`: `3.12`.
- `.envrc`, `flake.nix`: local dev environment.
- `.env` (optional, not present in repo): read by Compose for `C1_PORT`. Contents are never read or recorded here.

**Core Logic:**
- `src/validation_service_c1/receive_chunks.py`: HTTP layer and orchestration.
- `src/validation_service_c1/schema.py`: request validation.
- `src/validation_service_c1/detect_and_impute.py`: M2 imputation.
- `src/validation_service_c1/data_validation.py`: dataset reader and feature selection.

**Testing:**
- `test/validation_service_c1/receive_chunks_test.py`: endpoint tests.
- `test/validation_service_c1/detect_and_impute_test.py`: imputation tests.
- `test/validation_service_c1/data_validation_test.py`: dataset validation tests.
- `test/validation_service_c1/test_schemas.py`: schema tests.
- `test/tools/chunk_sender_test.py`: replay tool tests.

**Documentation and requirements:**
- `docs/requirements.md`: requirement IDs used in docstrings (`F1`, `M2`, etc.).
- `docs/docker.md`: container runbook.
- `src/validation_service_c1/README.md`: local run guide.

## Naming Conventions

**Files:**
- Python modules: `snake_case.py`, e.g. `receive_chunks.py`, `detect_and_impute.py`.
- Test files: `<module>_test.py` under `test/validation_service_c1/` and `test/tools/`. Exception: `test_schemas.py`. Use `_test.py` for new tests in this layout, matching the majority.
- Documentation: `UPPERCASE.md` for generated/analysis docs; `README.md` per directory; lowercase `docker.md` and `requirements.md` under `docs/`.
- Journals: `firstname_lastname.md` in `journals/`.

**Directories:**
- Lowercase, single-word or underscore-free: `src`, `test`, `tools`, `docs`, `journals`.
- Package directory uses snake_case with the distribution name: `validation_service_c1`.

**Identifiers in code:**
- Functions and variables: `snake_case` (`detect_and_impute`, `flag_missing`).
- Constants: `UPPER_SNAKE_CASE` (`SENSOR_DATA`, `ML_FEATURE_COLUMNS`, `CHUNK_SCHEMA`).
- Pydantic models: `PascalCase` (`SensorRecord`, `SensorBatch`, `SensorObservation`).
- Derived flag columns: `<sensor>_imputed` (e.g. `temperature_imputed`).

## Where to Add New Code

**New HTTP endpoint (F3, F4, F5: forward to C2, quality report, model info):**
- Route handler: `src/validation_service_c1/api.py` (currently empty; import and include into `receive_chunks.app` with `app.include_router(...)`, or move the `app` definition there and keep `receive_chunks.py` as the uvicorn target). Keep the uvicorn target string `validation_service_c1.receive_chunks:app` stable, since it appears in `Dockerfile`, `src/validation_service_c1/README.md`, and `.github` workflows.
- Request/response models: `src/validation_service_c1/schema.py`.
- Tests: `test/validation_service_c1/receive_chunks_test.py` (or a new `test/validation_service_c1/api_test.py`).

**New ML capability (M3 corrupted measurements, M4 drift, M5 quality reports):**
- Implementation: a new module `src/validation_service_c1/<capability>.py` (e.g. `corruption_detection.py`, `drift_detection.py`, `quality_report.py`), following the pure-function style of `detect_and_impute.py`.
- Feature selection: use `select_ml_features` from `src/validation_service_c1/data_validation.py`; never include target columns listed in `TRAINING_TARGET_COLUMNS` or `EXCLUDED_FEATURE_COLUMNS` (requirement M6).
- Tests: `test/validation_service_c1/<capability>_test.py`.

**New missing-value strategy or change to M2:**
- Implementation: `src/validation_service_c1/detect_and_impute.py`.
- Tests: `test/validation_service_c1/detect_and_impute_test.py`.

**New request field or enum value:**
- Schema: `src/validation_service_c1/schema.py` (`SensorRecord` and, for runtime datasets, `SensorObservation` in `data_validation.py`).
- Also update `CHUNK_SCHEMA` in `receive_chunks.py` and `COLUMNS` in `tools/chunk_sender.py`.

**New dataset reader or loader:**
- Implementation: `src/validation_service_c1/data_validation.py` (runtime data) or `tools/` for one-off scripts.

**New replay or operational script:**
- Implementation: `tools/<name>.py`, tests in `test/tools/<name>_test.py`.
- Must be copied into the image explicitly if it is needed at runtime (see `Dockerfile` `replay` and `runtime` stages).

**Utilities:**
- Shared helpers: create `src/validation_service_c1/<name>.py`. There is no `utils` module yet; `src/validation_service_c1/__init__.py` currently holds only a `hello()` stub and should not be extended for logic.

**Configuration:**
- Environment-based settings: none exist. If added, put them in a new `src/validation_service_c1/config.py` and read from environment variables; do not commit `.env`.

## Special Directories

**`src/validation_service_c1/`:**
- Purpose: Installable package.
- Generated: No.
- Committed: Yes.

**`.venv/` (created locally or in the Docker build, not in repo):**
- Purpose: uv virtual environment (`/app/.venv` inside the image).
- Generated: Yes.
- Committed: No (ignored by `.gitignore`).

**`.planning/`:**
- Purpose: GSD planning and codebase maps.
- Generated: Yes.
- Committed: Per project workflow.

**`predictive_maintenance_data.parquet`:**
- Purpose: Source dataset for replay and tests.
- Generated: No (provided input).
- Committed: Yes via Git LFS (`.gitattributes`). Excluded from the service image; copied only in the `replay` target.

**`uv.lock`:**
- Purpose: Locked dependencies; the Dockerfile uses `uv sync --locked`, so the lock must be kept in sync with `pyproject.toml`.
- Generated: Yes (by `uv lock`).
- Committed: Yes.

---

*Structure analysis: 2026-11-30*
