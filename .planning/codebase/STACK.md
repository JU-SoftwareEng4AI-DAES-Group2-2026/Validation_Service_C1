---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# Technology Stack

**Analysis Date:** 2026-11-30

## Languages

**Primary:**
- Python 3.12 (`requires-python = ">=3.12"` in `pyproject.toml`, pinned in `.python-version`) - all application code in `src/validation_service_c1/` and tooling in `tools/` and `test/`

**Secondary:**
- HCL (Terraform) - Azure deployment in `main.tf`
- YAML - GitHub Actions in `.github/workflows/*.yml`, `compose.yaml`
- Nix - dev shell and packaging in `flake.nix` (uv2nix based, Python 3.12 from nixpkgs)
- Markdown/PlantUML - docs in `README.md`, `docs/docker.md`, `docs/requirements.md`, `journals/*.md`

## Runtime

**Environment:**
- CPython 3.12 (container base image `python:3.12-slim-bookworm`, see `Dockerfile`)
- Linux container is the supported runtime; Windows/macOS use Docker Desktop in Linux mode

**Package Manager:**
- uv 0.12.7 (copied from `ghcr.io/astral-sh/uv:0.12.7` in `Dockerfile`; `astral-sh/setup-uv` in CI)
- Build backend: `uv_build>=0.12.10,<0.13.0` (`[build-system]` in `pyproject.toml`)
- Lockfile: present (`uv.lock`, ~370 KB). Installs always use `uv sync --locked` so the lock is never re-resolved in Docker or CI.

## Frameworks

**Core:**
- FastAPI (`fastapi[standard]>=0.165.0`, locked 0.165.0) - HTTP API in `src/validation_service_c1/receive_chunks.py`; app title "F1 - Chunk Validation Service", exposes `/health`, `/v1/chunks`, `/docs`, `/openapi.json`
- Uvicorn (`uvicorn>=0.54.0`, locked 0.54.0) - ASGI server; started by the container `CMD` in `Dockerfile` on port 8000
- Pydantic v2 (`pydantic>=2.14.3`, locked 2.14.4) - request schemas in `src/validation_service_c1/schema.py` (`SensorRecord`, `SensorBatch`, `extra="forbid"`)

**Data processing:**
- Polars (`polars>=2.1.0`, locked 2.2.0) - DataFrame engine for validation and imputation (`src/validation_service_c1/detect_and_impute.py`, `src/validation_service_c1/data_validation.py`, `tools/chunk_sender.py`)
- NumPy (`numpy>=2.5.4`, locked 2.5.5) - numeric support
- fastexcel (`fastexcel>=0.21.0`, locked 0.21.0) - Excel reader backend used by `pl.read_excel` in `src/validation_service_c1/detect_and_impute.py`
- httpx (`httpx>=0.28.1`) and httpx2 (`httpx2>=2.16.2`) - declared runtime dependencies; no direct import found in `src/` or `tools/`

**Testing:**
- pytest (`pytest>=9.2.0`, locked 9.2.0, dev group) - tests in `test/`; run as `uv run pytest test`

**Build/Dev:**
- Ruff (`ruff>=0.17.6` locked 0.17.6; pre-commit pins v0.17.5) - lint and format, configured through pre-commit hooks `ruff-check --fix` and `ruff-format`
- ty (`ty>=0.0.108`, locked 0.0.109; pre-commit pins v0.0.108) - static type checker, run in `.github/workflows/typecheck.yml` as `uv run --locked ty check`
- prek (`prek>=0.5.11`, dev group) - pre-commit runner
- pre-commit-hooks v6.0.0 - `check-json`, `check-yaml`, `trailing-whitespace`, `end-of-file-fixer`, `name-tests-test`, `check-merge-conflict` (`.pre-commit-config.yaml`)
- Docker / Docker Compose v2 (2.20+) - multi-stage build in `Dockerfile`, orchestration in `compose.yaml`
- Nix flakes (`flake.nix`, `flake.lock`, `.envrc` uses `use flake`) - optional reproducible dev shell; nixpkgs 26.05 channel
- direnv (`.envrc`: `source_env .env`, `use flake`)
- Terraform (`main.tf`) - azurerm `=4.46.0`, azapi `~> 1.13`, kubernetes `2.37.1` providers (kubernetes provider block is commented out)

## Key Dependencies

**Critical:**
- `fastapi[standard]` - pulls in Starlette, Pydantic and standard extras; defines the entire public API surface
- `polars` - all tabular validation, parsing and imputation logic runs on Polars frames; `CHUNK_SCHEMA` in `receive_chunks.py` fixes dtypes explicitly
- `pydantic` - input validation; `RequestValidationError` is remapped to HTTP 422 by a custom handler in `receive_chunks.py`
- `fastexcel` - required for Excel input in `detect_and_impute.py`

**Infrastructure:**
- `uvicorn` - process server and `--app-dir`/`--port` local entry point
- `numpy` - transitive numeric backend

## Data Assets

- `predictive_maintenance_data.parquet` (~26 MB, committed through Git LFS per `.gitattributes`) - replay dataset read by `tools/chunk_sender.py` via `pl.read_parquet(columns=COLUMNS)`. Not needed by the API image.
- `Project_description.pdf` - assignment brief (LFS).
- `predictive_maintenance_data.xlsx` is git-ignored; Excel input is supported but not committed.

## Configuration

**Environment:**
- No application settings are read from environment variables in `src/`. The only runtime knobs are the uvicorn CLI flags and the Compose variable `C1_PORT` (host port, default 8000, `compose.yaml`).
- A `.env` file at repo root is git-ignored and loaded only by direnv (`.envrc`) and Compose port override. Its contents are not documented here.
- `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`, `PATH` set in the runtime image (`Dockerfile`).
- `WEBSITES_PORT=8000` and `WEBSITES_ENABLE_APP_SERVICE_STORAGE=false` set as Azure app settings in `main.tf`.

**Build:**
- `pyproject.toml` - project metadata, dependencies, dev group, build system
- `uv.lock` - locked resolution
- `Dockerfile` - stages: `builder`, `test`, `runtime`, `replay`, `service` (default target for `docker build`)
- `compose.yaml` - services `validation-service` (target `service`) and `chunk-sender` (target `replay`, profile `demo`)
- `.dockerignore` - allow-list context: only `Dockerfile`, `pyproject.toml`, `uv.lock`, `README.md`, `src/`, `tools/`, `test/`, the parquet file
- `flake.nix` - Nix dev shell with `uv2nix` / `pyproject.nix` / `build-system-pkgs`
- `main.tf` - Azure resource group `daes-group2-2026-c1` (Denmark East), Linux B1 App Service plan, Linux web app `daes-c1-api` with SystemAssigned identity, `https_only = true`, `health_check_path = "/health"`. Backend is local; an S3 backend block is commented out.

## Container Images

- Build base: `python:3.12-slim-bookworm` (builder, test, runtime stages)
- Runtime user: non-root `app` (uid/gid 10001)
- Healthcheck: Python `urllib` GET `http://127.0.0.1:8000/health` expecting `{"status": "ok"}`
- Default CMD: `uvicorn validation_service_c1.receive_chunks:app --host 0.0.0.0 --port 8000`
- Test target CMD: `python -m pytest test -q -p no:cacheprovider`
- Image published as `ghcr.io/ju-softwareeng4ai-daes-group2-2026/validation-service` (`.github/workflows/container.yml`)

## Platform Requirements

**Development:**
- Python 3.12 and uv, or Docker Engine / Docker Desktop with Compose v2.20+ (documented as the primary path in `README.md`)
- Git LFS required to materialize `predictive_maintenance_data.parquet` and `Project_description.pdf` (CI uses `actions/checkout` with `lfs: true`)
- Local dev port 3333 is used in `src/validation_service_c1/README.md` (`uvicorn ... --port 3333`)

**Production:**
- Azure App Service (Linux, container) per `main.tf` and `.github/workflows/deploy.yml` (app name `daes-c1-api`, deployment via `azure/webapps-deploy@v2` from GHCR `:latest`)
- Container listens on port 8000; App Service maps via `WEBSITES_PORT`

---

*Stack analysis: 2026-11-30*
