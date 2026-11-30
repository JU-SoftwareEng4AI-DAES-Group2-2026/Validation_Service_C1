---
last_mapped_commit: 3ce92b55aabfaaaa56ee69a60edbef6bf25c0ea3
last_mapped_at: 2026-11-30
---
# External Integrations

**Analysis Date:** 2026-11-30

## APIs & External Services

**Downstream C1 -> C2 (planned, not implemented):**
- The assignment (`README.md` "Required API Capabilities", `Project_description.pdf`) requires C1 to POST cleaned data to C2 for fault prediction. No client code, URL config or HTTP call to C2 exists in `src/validation_service_c1/`.
- SDK/Client: none
- Auth: not defined

**Inbound client of C1 (implemented):**
- `tools/chunk_sender.py` - CLI replay client that POSTs JSON chunks to `POST /v1/chunks` using stdlib `urllib.request`. Default target `http://localhost:3333/v1/chunks` locally; `--url` overrides (Compose uses `http://validation-service:8000/v1/chunks`).
- `tools/docker_smoke_test.py` - smoke test that calls the running container API over `urllib.request`.

**Model / ML services:**
- None. No LLM, hosted ML or inference API is used. Imputation is pure Polars statistics computed from the incoming chunk (`src/validation_service_c1/detect_and_impute.py`).

## Data Storage

**Databases:**
- None. No ORM, database driver or connection string exists in the repository.

**File Storage:**
- Local filesystem only for datasets:
  - `predictive_maintenance_data.parquet` read by `tools/chunk_sender.py` (`DATA_PATH` resolves to repo root) and in the `replay` image stage
  - Excel/CSV readers in `src/validation_service_c1/detect_and_impute.py` (`pl.read_excel`, `pl.read_csv`) and `src/validation_service_c1/data_validation.py` (`read_sensor_parquet`, `read_sensor_csv`) accept file paths; the API itself receives JSON bodies and does not read files at request time.
- No writes to persistent storage. App Service storage is disabled (`WEBSITES_ENABLE_APP_SERVICE_STORAGE = "false"` in `main.tf`).

**Caching:**
- None

**Container registry:**
- GitHub Container Registry `ghcr.io` - image `ghcr.io/ju-softwareeng4ai-daes-group2-2026/validation-service`, pushed by `.github/workflows/container.yml` using `secrets.CONTAINER_REGISTRY_TOKEN` and `github.actor`. Azure App Service pulls the image anonymously via `docker_registry_url = "https://ghcr.io"` in `main.tf`.
- Base images from Docker Hub: `python:3.12-slim-bookworm`; uv binary from `ghcr.io/astral-sh/uv:0.12.7`.

## Authentication & Identity

**Auth Provider:**
- None for the API. Endpoints in `src/validation_service_c1/receive_chunks.py` are unauthenticated.
- Azure: the web app has a SystemAssigned managed identity (`identity` block in `main.tf`), but no role assignment is active (the `acr_pull_ca` role assignment is commented out).
- GitHub Actions uses `GITHUB_TOKEN` implicitly and the `CONTAINER_REGISTRY_TOKEN` secret for GHCR login.

## Monitoring & Observability

**Error Tracking:**
- None. Application Insights resource is defined only as a commented block in `main.tf`.

**Logs:**
- Python `logging` with logger `uvicorn.error` (`logger = logging.getLogger("uvicorn.error")` in `src/validation_service_c1/receive_chunks.py`), written to stdout/stderr and collected by `docker compose logs` or App Service.

**Health:**
- `GET /health` returns `{"status": "ok"}`; used by the Dockerfile `HEALTHCHECK`, Compose `--wait`, and Azure `health_check_path`.

**Security scanning:**
- CodeQL (`.github/workflows/codeql.yml`) for `actions` and `python`, on push/PR to `main` and weekly.

## CI/CD & Deployment

**Hosting:**
- Azure App Service (Linux web app `daes-c1-api`, plan `daes-c1-app-plan` B1, region `denmarkeast`, resource group `daes-group2-2026-c1`) defined in `main.tf`.

**CI Pipelines (GitHub Actions, `.github/workflows/`):**
- `build.yml` - "Build": `uv sync --locked --all-extras --dev` then `uv run pytest test`; runs on push to `main` and on pull requests. Uses `actions/cache` and `astral-sh/setup-uv`.
- `typecheck.yml` - "Type check": `uv run --locked ty check --output-format github` on pull requests.
- `container.yml` - "build docker container and push": validate job builds the `test` target, runs pytest in the container, runs `docker compose up --build --wait`, runs `tools/docker_smoke_test.py` inside the container, replays one day via `chunk-sender`, then (on non-PR events) builds and pushes to GHCR.
- `deploy.yml` - "Deploy to Azure Web App": triggered by `workflow_run` completion of the container workflow on `main` (or manual dispatch on `main`); deploys `ghcr.io/ju-softwareeng4ai-daes-group2-2026/validation-service:latest` with `azure/webapps-deploy@v2` using `secrets.AZURE_WEBAPP_PUBLISH_PROFILE` and `vars.AZURE_WEBAPP_NAME`. Environment name `Development`.
- `codeql.yml` - CodeQL Advanced analysis.
- CI checkout uses Git LFS (`lfs: true`) for the parquet dataset.

**Pre-commit:**
- `prek`/pre-commit hooks from `.pre-commit-config.yaml` (hooks listed in STACK.md).

## Environment Configuration

**Required env vars (runtime):**
- None required by the API. Optional: `C1_PORT` (Compose host port mapping, default 8000), read from `.env` or the shell.

**Required CI secrets and variables:**
- `secrets.CONTAINER_REGISTRY_TOKEN` - GHCR push in `container.yml`
- `secrets.AZURE_WEBAPP_PUBLISH_PROFILE` - Azure deploy in `deploy.yml`
- `vars.AZURE_WEBAPP_NAME` - Azure app name in `deploy.yml` (`daes-c1-api` default in workflow env)

**Secrets location:**
- GitHub repository secrets and variables. No secret files are committed. `.env` is git-ignored (`.gitignore`) and contents are not recorded here.
- Terraform state is local; `*.tfstate` and `*.tfvars` are git-ignored.

## Webhooks & Callbacks

**Incoming:**
- `POST /v1/chunks` - accepts `SensorBatch` JSON (`src/validation_service_c1/schema.py`), validates, imputes missing values, returns a JSON result. Sender: chunk producers / `tools/chunk_sender.py`.
- `GET /health` - health probe.
- `GET /docs`, `GET /openapi.json` - FastAPI generated documentation.

**Outgoing:**
- None. No webhooks or callbacks are emitted. C2 forwarding and quality-report/model-info endpoints listed in `README.md` are not yet implemented.

---

*Integration audit: 2026-11-30*
