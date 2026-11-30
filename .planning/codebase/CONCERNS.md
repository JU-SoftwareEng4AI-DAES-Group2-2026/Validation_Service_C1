---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# Codebase Concerns

**Analysis Date:** 2026-11-30

## Scope Gap Against the C1 Specification (highest priority)

**The service implements only JSON schema validation plus per-machine median imputation. Most required C1 ML capabilities are absent.**
- Issue: `docs/requirements.md` (M1 to M5, F3 to F5, N3 to N8) and `Project_description.pdf` section 1.7.1 require validation, imputation, corruption detection, unusual-condition and drift detection, quality reports, forwarding to C2, a quality report GET and model information GET. Only imputation (M2) and schema checks exist. `README.md` acknowledges that C2 forwarding, model information, quality reports and the remaining ML capabilities are still to be implemented.
- Files: `src/validation_service_c1/receive_chunks.py`, `src/validation_service_c1/detect_and_impute.py`, `docs/requirements.md`, `README.md`
- Impact: The group-level pass criteria ("meaningful machine learning functionality", "model versioning", "monitoring capabilities") in the spec are not met. The "ML component" is a non-learned median fill, so no model exists to version, monitor or evaluate for accuracy.
- Fix approach: Prioritise, in order: (1) range and plausibility checks and a quality-flag column (spike, frozen, missing) that can be scored against the `anomaly` / `anomaly_type` labels in the parquet (for evaluation only, never as features, per M6); (2) a `GET` quality report endpoint; (3) a `GET` model-info endpoint returning a version string; (4) a forwarding client to C2 with a fallback when C2 is down (N5).

**No model versioning or traceability:**
- Issue: The only version string is `version = "0.1.0"` in `pyproject.toml`. Nothing in the API reports a model version, and there is no changelog.
- Files: `pyproject.toml`, `src/validation_service_c1/receive_chunks.py`
- Impact: Spec section 1.8.2 (explicit versions, documented changes, identify deployed version) is not satisfied. Sprint Review 2 explicitly asks for it.
- Fix approach: Add a `MODEL_VERSION` constant returned by a model-info endpoint and included in every `/v1/chunks` response; add `CHANGELOG.md`.

**No documented data partition:**
- Issue: The spec (1.4) requires documenting how the chronological split was made. `docs/requirements.md` lists F6 but no document describes the split. The replay tool hard-codes year 3 as the test window in `tools/chunk_sender.py` (`load_year3`), but nothing records that the first two years were used for training or validation.
- Files: `tools/chunk_sender.py`, `docs/requirements.md`
- Impact: Leakage risk once a trained model is added. The grader cannot verify the split.
- Fix approach: Add a data-partition section to `README.md` with exact date ranges (dataset runs 2012-01-14 00:00 to 2015-01-12 23:00 hourly; year 3 is 2014-01-14 to 2015-01-12) and a rule that `load_year3` data must never enter training code.

## Data Contract and Validation Issues

**Two divergent validation models for the same sensor record:**
- Issue: `src/validation_service_c1/schema.py` defines `SensorRecord` (used by the API) with `extra="forbid"`, `machine_id: min_length=1`, and operating-mode normalisation (`"high load"` becomes `HIGH_LOAD`). `src/validation_service_c1/data_validation.py` defines `SensorObservation` with `extra="ignore"`, a strict regex `^M(00[1-9]|0[1-9][0-9]|[1-9][0-9]{2})$` for `machine_id`, and no operating-mode normalisation. The two accept different inputs.
- Files: `src/validation_service_c1/schema.py`, `src/validation_service_c1/data_validation.py`
- Impact: A record such as `machine_id: "X1"` or `operating_mode: "high load"` is accepted by the API but would be rejected by the validator. Whichever rule set is used determines behaviour, and the two can drift apart.
- Fix approach: Use one model. Move the machine-id regex and mode normalisation into `schema.py` and have `data_validation.py` import it, or delete the duplicate.

**`data_validation.py` is not on any runtime path:**
- Issue: `read_sensor_csv`, `read_sensor_parquet`, `select_ml_features` and `SensorObservation` are imported only by `test/validation_service_c1/data_validation_test.py`. No API route, tool or Docker entry point calls them.
- Files: `src/validation_service_c1/data_validation.py`, `test/validation_service_c1/data_validation_test.py`
- Impact: About 180 lines of code are tested but not exercised in production. The CSV and Parquet ingestion paths are unreachable, so tests give false confidence about the deployed behaviour.
- Fix approach: Either wire the validator into `receive_chunks.py` (recommended, see the first concern) or remove it.

**Mode vocabulary does not match the dataset specification:**
- Issue: The spec lists operating modes `high load`, `normal load`, `idle`. The API accepts `NORMAL`, `HIGH_LOAD`, `IDLE` and `OVERLOAD`. The parquet contains `OVERLOAD` (about 26,234 rows of 525,600). `OVERLOAD` is not in the spec.
- Files: `src/validation_service_c1/schema.py`, `src/validation_service_c1/data_validation.py`, `predictive_maintenance_data.parquet`
- Impact: Undocumented vocabulary could be interpreted as valid input by other teams. Teams C2 and C3 may not expect it.
- Fix approach: Confirm `OVERLOAD` with the other teams and record the agreed API contract in `docs/requirements.md` or an OpenAPI description.

**Extra fields are rejected, so full dataset rows fail:**
- Issue: `SensorRecord` uses `extra="forbid"`. The dataset rows include `anomaly`, `anomaly_type`, `failure_*`, `maintenance_action`, `priority`, `concept_drift_active` and more. A client that posts unmodified dataset rows gets HTTP 422.
- Files: `src/validation_service_c1/schema.py`
- Impact: Brittle integration with upstream producers. Conversely, the strict mode is good for catching typos; the trade-off is undocumented.
- Fix approach: Document the accepted contract explicitly. If upstream sends extra fields, switch to `extra="ignore"` and note the ignored fields in the response.

**No range, plausibility or duplicate checks:**
- Issue: Any finite float is accepted. The parquet temperature ranges from about 26.5 to 1091.8, and rpm reaches about 3600.8, with no check against physical plausibility. The API also does not reject duplicate `(machine_id, timestamp)` pairs or check ordering within a chunk.
- Files: `src/validation_service_c1/schema.py`, `src/validation_service_c1/receive_chunks.py`
- Impact: Sensor spikes and corrupted values flow into downstream services unflagged. Duplicates inflate medians and counts.
- Fix approach: Add per-sensor plausible ranges (derived from the training period only, to respect the test-set rule) and duplicate detection, returning them as flags.

**Timezone handling is untested and probably fragile:**
- Issue: `CHUNK_SCHEMA` in `src/validation_service_c1/receive_chunks.py` uses a naive `pl.Datetime`. `SensorRecord.timestamp` is a `datetime` with no normalisation. A timezone-aware value such as `"2014-01-14T00:00:00+02:00"` is likely to fail when the Polars DataFrame is built. That failure happens inside the `try` block and is reported as HTTP 500 "imputation (M2) failed", which misclassifies a client error. This is a likely outcome from reading the code, not verified by a test.
- Files: `src/validation_service_c1/receive_chunks.py`, `src/validation_service_c1/schema.py`
- Impact: A client error becomes a server error, and the 500 message is misleading.
- Fix approach: Reject aware timestamps with a 422 in `SensorRecord`, or convert to UTC explicitly. Add a test in `test/validation_service_c1/receive_chunks_test.py`.

## Imputation Logic

**Imputation uses only the incoming chunk:**
- Issue: `impute()` in `src/validation_service_c1/detect_and_impute.py` computes medians per `(machine_id, operating_mode)` and falls back to the per-machine median, both within the request's own chunk. The chunk sender posts one machine-day (24 readings), so a missing value at 03:00 is filled from the same day's readings only.
- Files: `src/validation_service_c1/detect_and_impute.py`
- Impact: Imputation quality depends on chunk size and clients' batching. A single-reading chunk gives an imputed value equal to that reading. Values that are null for a whole machine-day remain null (`still_null`) and are not flagged as a quality problem.
- Fix approach: Keep a per-machine rolling state (or a stored reference profile from the training period) and document the strategy and its limits.

**Dead code and misleading calls in the imputation pipeline:**
- Issue: `detect_and_impute()` calls `detect(df)` and `detect(imputed_df)` and discards both results. `detect()` has a commented-out `print`. The `__main__` block and `load_data()` read `predictive_maintenance_data.xlsx`, which is gitignored and not in the repository, so that path cannot run.
- Files: `src/validation_service_c1/detect_and_impute.py`
- Impact: Wasted work per request and confusion for readers about what the pipeline does.
- Fix approach: Remove the discarded calls and the xlsx `load_data` path (or update it to parquet). Keep `load_data` in tests only if still needed.

**Dataset missing-value profile is not exercised by the tests:**
- Issue: In the committed parquet, only `temperature` has nulls (1,076 of 525,600 rows). `vibration`, `pressure`, `rpm` and `power` have none. The labelled anomaly `missing value` type is not checked against actual nulls. Imputation is therefore tested mostly on synthetic data.
- Files: `predictive_maintenance_data.parquet`, `test/validation_service_c1/detect_and_impute_test.py`
- Impact: Confidence in imputation on realistic data is unverified. The "accuracy checks" required by spec 1.8.4 do not exist.
- Fix approach: Add an accuracy test that masks known values in year 1 or 2 data, imputes them, and reports the error. Use only training-period data.

## API Security and Robustness

**No authentication, rate limiting or request size limit:**
- Issue: `POST /v1/chunks` in `src/validation_service_c1/receive_chunks.py` has no authentication. `SensorBatch.records` in `src/validation_service_c1/schema.py` has `min_length=1` and no maximum. The Azure Web App (`main.tf`, `azurerm_linux_web_app.c1_api`) is publicly reachable over HTTPS.
- Files: `src/validation_service_c1/receive_chunks.py`, `src/validation_service_c1/schema.py`, `main.tf`
- Impact: Anyone who can reach the host can post arbitrarily large chunks (memory exhaustion in Polars and in the JSON response, since the response echoes all records) or flood the endpoint.
- Fix approach: Add `max_length` on `records` and a body-size limit at the proxy; add an API key or Azure auth; cap response size or return summaries only.

**Internal exception text returned to clients:**
- Issue: On imputation failure, `receive_chunk` returns `f"{type(exc).__name__}: {exc}"` in the 500 body.
- Files: `src/validation_service_c1/receive_chunks.py`
- Impact: Leaks implementation details (library versions, internal messages) to untrusted callers.
- Fix approach: Log the detail server-side (already done with `logger.exception`) and return a generic message with a correlation id.

**Empty module and template leftovers:**
- Issue: `src/validation_service_c1/api.py` is an empty file (0 bytes). `src/validation_service_c1/__init__.py` contains the template `hello()` function returning "Hello from validation-service-c1!". Neither is used.
- Files: `src/validation_service_c1/api.py`, `src/validation_service_c1/__init__.py`
- Impact: Misleading structure. A future contributor may put code in `api.py` that nothing imports.
- Fix approach: Delete `api.py`, or move the FastAPI app into it and make `receive_chunks.py` the thin entry point. Remove `hello()`.

**Inconsistent ports and bind addresses:**
- Issue: The local `__main__` block in `receive_chunks.py` binds `127.0.0.1:3333`. The Dockerfile binds `0.0.0.0:8000`. `tools/chunk_sender.py` defaults to `localhost:3333`. `README.md` explains the Windows reserved-range reason for 3333.
- Files: `src/validation_service_c1/receive_chunks.py`, `Dockerfile`, `tools/chunk_sender.py`, `README.md`
- Impact: Easy to misconfigure. Running the sender without `--url` against the container silently fails.
- Fix approach: Read the port from an environment variable with one default, and use it in all three places.

## Dependencies

**Unused and unusual runtime dependencies:**
- Issue: `pyproject.toml` lists `httpx`, `httpx2`, `numpy` and `fastexcel`. A search of `src`, `test` and `tools` finds no imports of `httpx`, `httpx2` or `numpy`. `fastexcel` is used only by the dead xlsx `load_data` path. `httpx2` is not the well-known `httpx` package name.
- Files: `pyproject.toml`, `uv.lock`
- Impact: Larger image and attack surface. An unfamiliar package name is a supply-chain risk.
- Fix approach: Remove unused packages, then run `uv lock` and check the diff. Verify the provenance of `httpx2` on PyPI before keeping it.

**Lower-bound-only version pins and loose dev tooling:**
- Issue: All dependencies use `>=` lower bounds in `pyproject.toml`. Dev tools are `ruff>=0.17.6` and `ty>=0.0.108`, but `.pre-commit-config.yaml` pins `ruff-pre-commit` at `v0.17.5` and `ty-pre-commit` at `v0.0.108`. The two ruff versions disagree.
- Files: `pyproject.toml`, `.pre-commit-config.yaml`
- Impact: Local lint results can differ from CI. The lock file limits runtime drift, but dev tooling can still diverge.
- Fix approach: Align the ruff version in `pyproject.toml` and `.pre-commit-config.yaml`.

## CI/CD and Deployment

**Mutable image tag deployed to production:**
- Issue: `.github/workflows/deploy.yml` deploys `ghcr.io/.../validation-service:latest`. `main.tf` also references `:latest`. The tag is not tied to a commit or version.
- Files: `.github/workflows/deploy.yml`, `main.tf`, `.github/workflows/container.yml`
- Impact: A deployed version cannot be traced back to a commit, which conflicts with the spec's traceability goal. Rollback is not possible by tag.
- Fix approach: Tag images with the commit SHA as well as `latest`, and deploy the SHA tag.

**Image is rebuilt in the push job instead of reusing the tested image:**
- Issue: `.github/workflows/container.yml` builds and tests the `test` target in the `validate` job, then runs `docker build . --tag $IMAGE_NAME` again in the `push` job without the `--target` used in validation. The published image is not the one that passed the smoke test.
- Files: `.github/workflows/container.yml`
- Impact: Small risk of divergence between tested and published images, and wasted build time.
- Fix approach: Build once, save or push a staging tag, test that digest, and promote it.

**Inconsistent action pinning:**
- Issue: `build.yml` pins actions to full commit SHAs. `container.yml` uses `actions/checkout@v6`, `deploy.yml` uses `azure/webapps-deploy@v2`, `codeql.yml` uses `@v4` and `@v7`, and `typecheck.yml` uses `@v7.0.1` and `@v10.3.3` tags.
- Files: `.github/workflows/*.yml`
- Impact: Inconsistent supply-chain posture. Tag references can be moved by the action owner.
- Fix approach: Pin all third-party actions to commit SHAs, as `build.yml` already does.

**Tests run twice and the replay assertion is brittle:**
- Issue: `build.yml` runs `uv run pytest test`, and `container.yml` runs the same tests inside Docker. The replay step asserts exactly 20 lines in `replay.log` with `records -> 200`, which breaks if the replay window or machine count changes. `tools/chunk_sender.py` always exits 0 even when every POST fails, so the CI assertion is the only failure signal.
- Files: `.github/workflows/build.yml`, `.github/workflows/container.yml`, `tools/chunk_sender.py`
- Impact: Slow pipeline. A failing replay depends on log parsing.
- Fix approach: Make `chunk_sender.py` return a non-zero exit code when any POST fails, and assert on that exit code.

**Terraform state and providers not pinned:**
- Issue: `main.tf` declares a local state backend (the S3 backend is commented out). The `random` provider is used (`random_integer.ri`) without being declared in `required_providers`. `kubernetes` and `azapi` providers are declared but unused. No `.terraform.lock.hcl` is committed.
- Files: `main.tf`
- Impact: Local state can be lost, and provider versions can change between runs.
- Fix approach: Declare the `random` provider, remove unused providers, commit the lock file, and configure a remote backend.

**Azure `WEBSITES_PORT` and health check couple to Compose defaults:**
- Issue: `main.tf` sets `WEBSITES_PORT = "8000"` and a health check at `/health`. `compose.yaml` maps host `${C1_PORT:-8000}`. These are consistent today, but the three definitions are not linked.
- Files: `main.tf`, `compose.yaml`, `Dockerfile`
- Impact: Changing one without the others breaks deployment silently.
- Fix approach: Document the coupling in `docs/docker.md` or derive values from one variable.

## Test Coverage Gaps

**No accuracy, drift or model tests exist:**
- What's not tested: Model accuracy against labelled anomalies, drift detection, and any ML behaviour. The required "accuracy checks" (spec 1.8.4) have no counterpart.
- Files: `test/validation_service_c1/` (76 test functions in total)
- Risk: Nothing can detect a regression in detection quality, because detection does not exist yet.
- Priority: High, once a model is added.

**Replay failure handling is not tested against a live server:**
- What's not tested: Selection and chunking logic in `tools/chunk_sender.py` is covered by `test/tools/chunk_sender_test.py`, but HTTP failure paths (non-200 responses, network timeouts) are not exercised against a live server.
- Files: `tools/chunk_sender.py`, `test/tools/chunk_sender_test.py`
- Risk: Silent failure of replay in local runs (exit code 0 on all failures).
- Priority: Medium.

**Smoke test uses `assert` statements:**
- What's not tested: `tools/docker_smoke_test.py` uses `assert` for all checks. Running Python with `-O` strips them, so the smoke test would pass silently.
- Files: `tools/docker_smoke_test.py`
- Risk: False green in CI if the script is run with optimisations.
- Priority: Low. Replace with explicit `if ...: raise SystemExit(1)`.

**Timezone and duplicate-input cases are untested:**
- What's not tested: Timezone-aware timestamps, duplicate `(machine_id, timestamp)` pairs, and very large chunks.
- Files: `test/validation_service_c1/receive_chunks_test.py`, `test/validation_service_c1/test_schemas.py`
- Risk: See the Data Contract section above.
- Priority: Medium.

## Monitoring and Observability

**Only a liveness endpoint exists:**
- Issue: `GET /health` in `src/validation_service_c1/receive_chunks.py` returns a static `{"status": "ok"}`. There are no metrics (request counts, latency, 422 and 500 rates, null rates per sensor), no structured logs, and no data-quality or drift signals.
- Files: `src/validation_service_c1/receive_chunks.py`
- Impact: Spec 1.8.5 (service health, model behaviour, prediction quality, data quality, concept drift) is not met. Imputation-rate spikes or upstream outages would go unnoticed.
- Fix approach: Expose a Prometheus-style `/metrics` endpoint or structured logs with per-chunk `imputed_per_sensor` and `still_null` counts, and document a drift strategy using `concept_drift_active` as an evaluation-only label.

## Documentation Drift

**Code comments use requirement IDs and internal labels without definitions:**
- Issue: `receive_chunks.py` refers to "F1", "M2" and "FAILURE 1/2"; `schema.py` refers to "the issue's exact spelling". Neither term is defined in code or in `README.md`.
- Files: `src/validation_service_c1/receive_chunks.py`, `src/validation_service_c1/schema.py`
- Impact: New contributors cannot map labels to the requirement table in `docs/requirements.md`.
- Fix approach: Link each label to its entry in `docs/requirements.md`, or replace it with descriptive names.

**Malformed docstring in the request model:**
- Issue: The `SensorBatch` docstring in `src/validation_service_c1/schema.py` runs sentences together ("records.Validate every item...") and mixes two topics.
- Files: `src/validation_service_c1/schema.py`
- Impact: Appears in the generated OpenAPI description at `/docs`.
- Fix approach: Rewrite it as one short paragraph.

**README and CI describe the same flow differently:**
- Issue: `README.md` says the processing path is "JSON input validation followed by missing-value detection and imputation", and `docs/docker.md` says the replay "does not train a model". Both are accurate, but `receive_chunks.py` names the imputation step "M2" in messages returned to clients (for example "imputation (M2)" in the 500 body). Other teams will see that internal label in API responses.
- Files: `src/validation_service_c1/receive_chunks.py`, `README.md`, `docs/docker.md`
- Impact: Internal naming leaks into the public contract.
- Fix approach: Use plain stage names in responses ("imputation") and keep codes in docs only.

---

*Concerns audit: 2026-11-30*
