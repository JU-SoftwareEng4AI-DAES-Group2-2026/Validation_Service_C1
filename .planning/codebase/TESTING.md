---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# Testing Patterns

**Analysis Date:** 2026-11-30

## Test Framework

**Runner:**
- pytest `>=9.2.0` (dev dependency in `pyproject.toml`, locked in `uv.lock`)
- Config: no `[tool.pytest.ini_options]` in `pyproject.toml`; no `pytest.ini`, `setup.cfg`, or `conftest.py` exists. Pytest runs with defaults.

**Assertion Library:**
- Plain `assert` statements (pytest rewriting). Exception checks use `pytest.raises(...)`, and approximate float checks use `pytest.approx` (`test/validation_service_c1/detect_and_impute_test.py`).
- Pydantic `ValidationError` objects are inspected via `error.value.errors()` to assert field location (`loc`) and error `type`.

**Other test dependencies:**
- `fastapi.testclient.TestClient` for in-process API tests (`test/validation_service_c1/receive_chunks_test.py`).
- Standard library `http.server` for a real local HTTP stub (`test/tools/chunk_sender_test.py`).

**Run Commands:**
```bash
uv sync --locked --all-extras --dev   # Install project and dev deps (CI does this)
uv run pytest test                    # Run all tests (CI: .github/workflows/build.yml)
uv run pytest test -q -p no:cacheprovider   # Same as the container image (Dockerfile CMD)
uv run pytest test/validation_service_c1/receive_chunks_test.py   # One module
uv run pytest test -k "imput"         # Keyword filter
uv run --locked ty check              # Type check (CI: .github/workflows/typecheck.yml)
uv run ruff check . && uv run ruff format --check .   # Lint and format check
```
- Watch mode: not configured.
- Coverage: no coverage tool (`pytest-cov`) is a dependency or configured. Coverage command: not available without adding a dependency.

## Test File Organization

**Location:**
- All tests are in a top-level `test/` directory, separate from the source in `src/`. Tests are not co-located.
- Sub-folders mirror the source area: `test/validation_service_c1/` for package modules and `test/tools/` for scripts in `tools/`.

**Naming:**
- Files: `*_test.py` (e.g. `data_validation_test.py`, `detect_and_impute_test.py`, `receive_chunks_test.py`, `chunk_sender_test.py`). Exception: `test/validation_service_c1/test_schemas.py`. Pre-commit hook `name-tests-test` (`.pre-commit-config.yaml`) enforces the naming convention; new files should follow `*_test.py`.
- Functions: `test_<behaviour in words>`, e.g. `test_valid_chunk_returns_200_and_summary`, `test_impute_falls_back_to_machine_median_when_mode_has_no_readings`.
- Classes: none. All tests are module-level functions.

**Structure:**
```
test/
├── validation_service_c1/
│   ├── data_validation_test.py      # M1 ingestion: CSV/Parquet, SensorObservation (17 tests)
│   ├── detect_and_impute_test.py    # M2 imputation maths and load_data
│   ├── receive_chunks_test.py       # F1 FastAPI endpoint: 200/422/500 paths
│   └── test_schemas.py              # SensorRecord / SensorBatch request model
└── tools/
    └── chunk_sender_test.py         # tools/chunk_sender.py: loading, chunking, CLI, HTTP post
```
- Helper scripts under `tools/` (e.g. `tools/docker_smoke_test.py`) are not in `test/`. `docker_smoke_test.py` is run against a live container, not by pytest. Do not expect pytest to collect it.

## Test Structure

**Suite Organization:**
Each module has a module docstring stating its scope, then fixtures, then grouped tests separated by comment banners. Example from `test/validation_service_c1/receive_chunks_test.py`:
```python
client = TestClient(app)


def make_record(hour=0, machine_id="M001", mode="NORMAL", **overrides):
    """Build one valid raw reading. Pass e.g. temperature=None to override a field."""
    record = {...}
    record.update(overrides)
    return record


def post(records):
    return client.post("/v1/chunks", json={"records": records})


# --------------------------------------------------------------------------
# Validation failures (422): M2 must never be called
# --------------------------------------------------------------------------
@pytest.fixture
def m2_must_not_run(monkeypatch):
    def boom(df):
        raise AssertionError("M2 was called for an invalid chunk")

    monkeypatch.setattr(receive_chunks, "detect_and_impute", boom)


def test_bad_operating_mode_is_rejected_with_location(m2_must_not_run):
    response = post([make_record(0), make_record(1, mode="banana")])
    ...
```

**Patterns:**
- **Builder helpers** produce valid default objects and accept overrides via `**overrides` or keyword arguments: `make_record` in `receive_chunks_test.py`, `make_day` in `chunk_sender_test.py`, and the `observation` fixture in `data_validation_test.py`. Always override one field at a time rather than rebuilding the whole record.
- **Setup:** fixtures return fresh dicts/frames per test (`valid_record` in `test_schemas.py`; `df` in `detect_and_impute_test.py`). Do not share mutable module-level data between tests.
- **Teardown:** none explicit. Temporary files use pytest's `tmp_path` fixture; servers use `yield` fixtures that call `httpd.shutdown()` after the test (`server` fixture in `chunk_sender_test.py`).
- **Assertion style:** assert on the whole response shape where useful (`assert body["still_null"]["temperature"] == 0`) and on specific error fields (`error["record_index"] == 1`, `error["error_type"] == "literal_error"`).
- Parametrised tests are common: `@pytest.mark.parametrize` for operating-mode spellings, invalid metadata, missing measurements, and required fields (`data_validation_test.py`, `test_schemas.py`).
- Stacked `parametrize` decorators produce a cartesian product: `test_invalid_measurements` in `data_validation_test.py` runs for each measurement field and each bad value.

## Mocking

**Framework:** pytest `monkeypatch` fixture only. `unittest.mock` is not used.

**Patterns:**
```python
# Replace a module-level collaborator with a stub that fails loudly (receive_chunks_test.py)
@pytest.fixture
def m2_must_not_run(monkeypatch):
    def boom(df):
        raise AssertionError("M2 was called for an invalid chunk")

    monkeypatch.setattr(receive_chunks, "detect_and_impute", boom)


# Replace a function to simulate a crash (receive_chunks_test.py)
def test_m2_crash_returns_500_with_description(monkeypatch):
    def boom(df):
        raise RuntimeError("imputer exploded")

    monkeypatch.setattr(receive_chunks, "detect_and_impute", boom)


# Avoid real sleeping and CLI argument coupling (chunk_sender_test.py)
monkeypatch.setattr(sys, "argv", ["chunk_sender.py", *args])
monkeypatch.setattr(chunk_sender.time, "sleep", sleeps.append)
monkeypatch.setattr(chunk_sender, "DATA_PATH", path)

# Replace a Polars reader in detect_and_impute_test.py
monkeypatch.setattr(pl, "read_excel", lambda _path: ...)
```

**What to Mock:**
- The imputation step (`detect_and_impute` in `receive_chunks`) when testing the API's validation or error paths, so that M2 is verified not to run.
- Time (`time.sleep`) and CLI arguments (`sys.argv`) for `tools/chunk_sender.py`.
- Data-file locations (`DATA_PATH`) by pointing them at a `tmp_path` file.
- External readers such as `pl.read_excel` when the test is about parsing logic, not the file format.

**What NOT to Mock:**
- Pydantic models and validators: tests use the real `SensorObservation`, `SensorRecord`, and `SensorBatch`.
- Polars transformations: `impute`, `flag_missing`, `detect` run on real small frames.
- The FastAPI app: the endpoint tests use the real `TestClient(app)`.
- Real HTTP: `chunk_sender_test.py` starts a real `HTTPServer` on `127.0.0.1` with port `0` rather than mocking `urllib`.

## Fixtures and Factories

**Test Data:**
Small, in-memory synthetic data is preferred. The real dataset (`predictive_maintenance_data.parquet`) is never loaded by unit tests.
```python
# detect_and_impute_test.py: explicit frame with a documented null layout
@pytest.fixture
def df() -> pl.DataFrame:
    """A chunk from two machines with one missing temperature and rpm.
    Row 3 (machine a, NORMAL) is missing temperature; row 4 (machine a, IDLE)
    is missing rpm and is the only IDLE row for that machine.
    """
    return pl.DataFrame({...})


# chunk_sender_test.py: a synthetic year-spanning parquet written to tmp_path
@pytest.fixture
def dataset(tmp_path, monkeypatch):
    rows = make_day(START) + make_day(YEAR3_START) + ...
    ...
```
- Fixtures that build multi-day data use dates tied to module constants (`START`, `YEAR3_START`, `YEAR3_END` in `chunk_sender_test.py`).
- Raw CSV text is built with the `csv` module, not by string concatenation: `csv_text(rows)` in `data_validation_test.py` uses `csv.writer`.

**Location:**
- Fixtures are defined inline at the top of the test module that uses them. There is no shared `conftest.py`; if a fixture is needed in more than one module, create `test/conftest.py` rather than copying it.
- Synthetic files are written to pytest's `tmp_path` and never committed.

## Coverage

**Requirements:** None enforced. No coverage threshold is configured and no coverage tool is installed.

**View Coverage:**
```bash
# Not configured. To measure, add pytest-cov to the dev group first, then:
uv run pytest test --cov=validation_service_c1 --cov-report=term-missing
```

## Test Types

**Unit Tests:**
- `test/validation_service_c1/data_validation_test.py`: `SensorObservation` field rules, CSV/Parquet ingestion, quoting, header rules, typed empty frames.
- `test/validation_service_c1/detect_and_impute_test.py`: null counting, flag creation, median imputation by machine and mode, fallback to machine median, `load_data` parsing (with `read_excel` monkeypatched).
- `test/validation_service_c1/test_schemas.py`: `SensorRecord` and `SensorBatch` request-model validation.
- `test/tools/chunk_sender_test.py`: `load_year3`, `select` filters, `make_chunks` (chunk size, determinism, JSON formatting), CLI options (`--dry-run`, `--days`, `--interval`, `--url`), `post_chunk` error handling.

**Integration Tests (in-process API):**
- `test/validation_service_c1/receive_chunks_test.py`: real FastAPI app with `TestClient`. Covers the 200 success path with real imputation, 422 rejections (with the M2 stub asserting non-invocation), and a 500 response when M2 raises. Module docstring states that imputation maths is covered elsewhere.
- `test/tools/chunk_sender_test.py::test_main_posts_every_chunk`: end-to-end sender-to-stub-server flow.

**Smoke / Container Tests:**
- `tools/docker_smoke_test.py` exercises a running container (default `http://127.0.0.1:8000`): health, multi-machine imputation, invalid-input rejection, and empty-records rejection. It prints `PASS:` on success. It is run manually or from `.github/workflows/container.yml` and is not collected by pytest. See `docs/docker.md`.

**E2E Tests:** Not used as a separate framework.

## Common Patterns

**Async Testing:**
- Not used. The API endpoints are plain `def` handlers, and the sender uses `urllib` synchronously. Do not introduce `pytest-asyncio` without need.

**Error Testing:**
```python
# Pydantic error location and type (data_validation_test.py)
with pytest.raises(ValidationError) as error:
    SensorObservation.model_validate({**observation, field: value})
assert error.value.errors()[0]["loc"] == (field,)

# ValueError with a line number (data_validation_test.py, line 170)
with pytest.raises(ValueError, match="CSV line 2"):
    read_sensor_csv(path)

# HTTP error body (receive_chunks_test.py)
response = post([make_record(0), make_record(1, mode="banana")])
assert response.status_code == 422
assert body["status"] == "rejected"
error = body["errors"][0]
assert error["record_index"] == 1
```
- Use `pytest.raises(..., match=...)` when the message content matters; check `error.value.errors()[0]["loc"]` when the field matters.
- For invalid inputs in the API, assert `status`, `stage`, and the exact `record_index`/`field` of the first error.

**Parametrised Edge Cases:**
```python
@pytest.mark.parametrize("value", [None, "", "  ", float("nan"), "NaN"])
def test_missing_measurements(observation: dict, field: str, value: object) -> None:
    result = SensorObservation.model_validate({**observation, field: value})
    assert getattr(result, field) is None
```

## Guidance for New Tests

- Place new tests under `test/<mirror of src or tools path>/` and name them `*_test.py`.
- Reuse the existing builder helper for the domain (`make_record`, `make_day`, `observation`) and override one field per case.
- Add a parametrised test for each new accepted spelling or rejected value rather than one test per case.
- Use `monkeypatch` to stub collaborators; use `tmp_path` for any file output.
- When changing the API contract, update both `test/validation_service_c1/receive_chunks_test.py` and `tools/docker_smoke_test.py` so the container smoke check stays in step.

---

*Testing analysis: 2026-11-30*
