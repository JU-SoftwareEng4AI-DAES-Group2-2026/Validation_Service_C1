---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# Coding Conventions

**Analysis Date:** 2026-11-30

## Naming Patterns

**Files:**
- Source modules are lowercase snake_case under the package `src/validation_service_c1/`: `api.py`, `data_validation.py`, `detect_and_impute.py`, `receive_chunks.py`, `schema.py`.
- `src/validation_service_c1/api.py` is an empty placeholder (0 lines). The FastAPI app actually lives in `src/validation_service_c1/receive_chunks.py`.
- Tests use the `*_test.py` suffix in `test/validation_service_c1/` and `test/tools/` (e.g. `test/validation_service_c1/data_validation_test.py`), matching the `name-tests-test` pre-commit hook. One exception: `test/validation_service_c1/test_schemas.py` uses the `test_` prefix. New tests should use `*_test.py`.
- Scripts live in `tools/` (`tools/chunk_sender.py`, `tools/docker_smoke_test.py`) and are not part of the installed package.

**Functions:**
- snake_case for all functions: `read_sensor_csv`, `select_ml_features`, `detect_and_impute`, `flag_missing`.
- Private helpers and pydantic validators are prefixed with an underscore or are decorated validators: `_normalise_operating_mode` in `src/validation_service_c1/schema.py`; `validate_timestamp` and `normalize_measurement` in `src/validation_service_c1/data_validation.py`.
- FastAPI route handlers are plain names: `receive_chunk`, `health`, `validation_error_handler` in `src/validation_service_c1/receive_chunks.py`.
- Test functions use `test_` plus a descriptive phrase: `test_valid_chunk_returns_200_and_summary`, `test_impute_uses_median_of_same_machine_and_mode`.

**Variables:**
- snake_case. Module-level constants are UPPER_SNAKE_CASE: `SENSOR_DATA`, `MACHINE`, `MODE` in `src/validation_service_c1/detect_and_impute.py`; `ML_FEATURE_COLUMNS`, `METADATA_COLUMNS`, `EXCLUDED_FEATURE_COLUMNS` in `src/validation_service_c1/data_validation.py`; `CHUNK_SCHEMA` and `logger` in `src/validation_service_c1/receive_chunks.py`.
- Dataframes are commonly named `df`, `data`, or `imputed`; the logging logger is `logger = logging.getLogger("uvicorn.error")`.

**Types:**
- Classes are PascalCase: `SensorRecord`, `SensorBatch` (`src/validation_service_c1/schema.py`), `SensorObservation` (`src/validation_service_c1/data_validation.py`).
- Pydantic models are the boundary types. Two models share the same concept but serve different purposes: `SensorRecord`/`SensorBatch` are strict API request models (`extra="forbid"`), while `SensorObservation` is a lenient CSV/Parquet ingestion model (`extra="ignore"`). Do not merge them without checking both contracts.
- Type hints are used throughout, with PEP 604 unions (`float | None`), `Literal[...]` for enumerations, and `list[...]`/`dict` builtins. The package ships a `py.typed` marker (`src/validation_service_c1/py.typed`).

## Code Style

**Formatting:**
- `ruff format` (pre-commit hook `ruff-format` in `.pre-commit-config.yaml`, ruff `v0.17.5`). Formatting is the ruff/Black style: double quotes, trailing commas on multi-line calls, 88-column wrapping.
- No `[tool.ruff]` section exists in `pyproject.toml`, so ruff runs with its defaults. No `ruff.toml` or `.ruff.toml` is present.
- Some long lines exceed 88 columns in `tools/chunk_sender.py` and in the test output strings; prefer wrapping new code.

**Linting:**
- `ruff check --fix` runs in pre-commit (`.pre-commit-config.yaml`).
- Source code contains `# noqa: TRY004` on `ValueError` raises in `src/validation_service_c1/data_validation.py`. These comments only have an effect if the `TRY` rule set is enabled, and the repository does not enable it. Treat them as documentation of intent, or enable the rule set explicitly if they must be enforced.
- Type checking: `ty check` runs in CI (`.github/workflows/typecheck.yml`, `uv run --locked ty check`) and as a pre-commit hook (`ty-pre-commit` `v0.0.108`).
- Pre-commit hygiene hooks: `check-json`, `check-yaml`, `trailing-whitespace`, `end-of-file-fixer`, `check-merge-conflict`, `name-tests-test`.

## Import Organization

**Order (observed in `src/validation_service_c1/receive_chunks.py` and `test/validation_service_c1/data_validation_test.py`):**
1. Standard library (`import logging`, `import csv`, `from datetime import datetime`, `from pathlib import Path`)
2. Third-party (`import polars as pl`, `from fastapi import FastAPI, HTTPException`, `from pydantic import BaseModel`, `import pytest`)
3. First-party / relative (`from .detect_and_impute import SENSOR_DATA, detect_and_impute`, `from .schema import SensorBatch` inside the package; `from validation_service_c1.receive_chunks import app` in tests)

**Path Aliases:**
- None. Modules within the package use relative imports (`from .schema import ...`). Tests import the package by absolute name `validation_service_c1`. `tools/chunk_sender.py` is loaded in tests via `importlib.util.spec_from_file_location` (see `test/tools/chunk_sender_test.py`) because it is a script, not a package module.

## Error Handling

**Patterns:**
- Validation errors in ingestion code are raised as `ValueError` with a human-readable location, not dropped silently. CSV errors use the 1-based line number (`f"CSV line {reader.line_num}: ..."`); Parquet errors use the row number (`f"Parquet row {row_number}: ..."`). See `read_sensor_csv` and `read_sensor_parquet` in `src/validation_service_c1/data_validation.py`.
- Chain original exceptions with `raise ... from exc` (for example `raise ValueError(...) from exc` in `SensorObservation` field validators).
- Pydantic `field_validator(..., mode="before")` is used to normalise input (`_normalise_operating_mode` in `src/validation_service_c1/schema.py`; `normalize_measurement` in `src/validation_service_c1/data_validation.py`). Validators return the unchanged value for non-string input and let pydantic report the type error.
- HTTP error mapping in `src/validation_service_c1/receive_chunks.py`:
  - 422: request fails the schema. A custom `RequestValidationError` handler (`validation_error_handler`) converts FastAPI errors into a `{"status": "rejected", "stage": "validation", ...}` body. The downstream imputation step is never called.
  - 500: any `Exception` from the imputation step is logged with `logger.exception("M2 imputation failed")` and re-raised as `HTTPException` with a structured `detail` dict (`"stage": "imputation (M2)"`).
- Use `status.HTTP_*` constants from `fastapi` rather than bare integers in new code (`status.HTTP_422_UNPROCESSABLE_CONTENT`, `status.HTTP_500_INTERNAL_SERVER_ERROR`).

## Logging

**Framework:** Standard library `logging`, obtained as `logging.getLogger("uvicorn.error")` so messages appear in the uvicorn error stream (`src/validation_service_c1/receive_chunks.py`).

**Patterns:**
- Use `logger.exception(...)` inside `except` blocks to capture tracebacks for unexpected failures.
- Expected validation rejections are returned as responses, not logged.
- `print` is used only in `tools/` scripts and in the `__main__` self-check blocks (`tools/docker_smoke_test.py`, `tools/chunk_sender.py`). Commented-out debug `print` remains in `src/validation_service_c1/detect_and_impute.py` (`# print(null_count_df)`); do not add new ones to the package.

## Comments

**When to Comment:**
- Comments explain *why* a constraint exists, especially where a bug was avoided. Examples: the explicit `CHUNK_SCHEMA` comment in `src/validation_service_c1/receive_chunks.py` (prevents Polars inferring a Null dtype), the "Accept common spellings" note in `src/validation_service_c1/schema.py`, and the `# Explicit types also handle header-only files` comment in `src/validation_service_c1/data_validation.py`.
- Field-level comments in `src/validation_service_c1/schema.py` describe each field's accepted format and example value (e.g. `# Example JSON value: "2012-01-14T00:00:00"`).

**JSDoc/TSDoc (docstrings):**
- Python docstrings are used on every public module, class, and function. Style is Google-like with `Args:` and `Returns:` sections for functions with several parameters (`detect`, `flag_missing`, `impute`, `detect_and_impute`, `load_data` in `src/validation_service_c1/detect_and_impute.py`).
- Short one-line docstrings are used for simple functions and tests (`"""Define one machine's record at one point in time."""`).
- Test functions also carry docstrings to state the behaviour under test (`test_detect_counts_nulls_per_sensor`, `test_sensor_null_for_whole_chunk_stays_null`).

## Function Design

**Size:** Functions are small and single-purpose. The detect-and-impute pipeline is split into `detect`, `flag_missing`, `impute`, and `detect_and_impute`, which composes them (`src/validation_service_c1/detect_and_impute.py`). Keep new processing steps in the same style.

**Parameters:**
- Accept `str | Path` for file paths and convert with `Path(path)` internally (`read_sensor_csv`, `read_sensor_parquet`).
- Accept and return `pl.DataFrame`. Column lists are constants (`SENSOR_DATA`, `ML_FEATURE_COLUMNS`), not hard-coded strings inside functions.
- Keyword-only arguments are not used in the existing code.

**Return Values:**
- Pure functions return new dataframes. `impute` and `flag_missing` return `df.with_columns(...)` and do not mutate the input.
- Ingestion functions never modify the source file (stated in docstrings of `read_sensor_csv` and `read_sensor_parquet`).
- API handlers return plain `dict` values, which FastAPI serialises.

## Module Design

**Exports:**
- Modules define public names directly; there is no `__all__`.
- `src/validation_service_c1/__init__.py` contains only a placeholder `hello()` function. Do not rely on it as a public API.

**Barrel Files:** Not used. Import from the concrete module (`from validation_service_c1.schema import SensorBatch`).

## Data and Schema Conventions

- Dataset column names are fixed by the source data: `timestamp`, `machine_id`, `operating_mode`, `temperature`, `vibration`, `pressure`, `rpm`, `power`. Training labels (`anomaly`, `anomaly_type`, `concept_drift_active`) and other extra columns must be excluded from runtime models and from the ML feature set. See the constants `TRAINING_TARGET_COLUMNS`, `EVALUATION_ONLY_COLUMNS`, and `EXCLUDED_FEATURE_COLUMNS` in `src/validation_service_c1/data_validation.py`.
- `machine_id` must match `^M(00[1-9]|0[1-9][0-9]|[1-9][0-9]{2})$` (M001 to M999 without M000). Enforced in `SensorObservation`; `SensorRecord` only requires a non-empty string.
- `operating_mode` values are the uppercase set `NORMAL`, `HIGH_LOAD`, `IDLE`, `OVERLOAD`. Common spellings are normalised before validation.
- Measurements may be `None`; they are imputed later, not rejected. `NaN` is treated as missing; `inf` is rejected.
- Use explicit Polars schemas when building frames from records (`CHUNK_SCHEMA` in `src/validation_service_c1/receive_chunks.py`; `runtime_schema` in `src/validation_service_c1/data_validation.py`) to avoid Null-dtype inference.

## Dependency and Tooling Conventions

- Python `>=3.12` (`pyproject.toml`, `.python-version`).
- Dependencies are managed with `uv`; `uv.lock` is committed and CI uses `uv sync --locked --all-extras --dev`. Do not hand-edit `uv.lock`.
- Dev group: `prek`, `pytest`, `ruff`, `ty` (`[dependency-groups] dev` in `pyproject.toml`).

---

*Convention analysis: 2026-11-30*
