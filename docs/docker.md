# Docker deployment (N1)

## Start C1 in one command

Requirements: Docker Engine with Compose v2 (2.20 or newer), or Docker Desktop
using Linux containers. Docker Desktop is sufficient on Windows and macOS;
WSL 2 must be enabled when using Docker Desktop's WSL backend on Windows.
Run all commands from the repository root. The first build downloads base images
and Python packages and needs internet access. Later starts reuse the image.

```bash
docker compose up --build --wait
```

This builds C1 and starts it in the background, waiting for `/health` to succeed.
The API runs on `0.0.0.0:8000` inside Docker and is published on host port 8000:

| Endpoint | Purpose |
| --- | --- |
| http://localhost:8000/health | Health response: `{"status":"ok","model_source":"registry"}` (`fallback` when the bundled model is used) |
| http://localhost:8000/docs | Interactive API documentation, including POST examples |
| http://localhost:8000/openapi.json | API schema |
| `POST http://localhost:8000/v1/chunks` | Validate and impute sensor chunks |
| http://localhost:8000/v1/model | Loaded unusual-condition model: name, version, alias, type |
| http://localhost:5000 | MLflow model registry UI |

```bash
docker compose ps
docker compose logs -f validation-service
docker compose --profile demo down
```

`down` stops and removes this project's containers and network. To restart after
code or dependency changes, run the start command again with `--build`.
No dataset, database, trained model file, credentials or local virtual environment
is required to run the current C1 API. Its imputation uses the incoming chunk.

If port 8000 is occupied, put `C1_PORT=8080` in a `.env` file in the repository
root, then run the start command and open http://localhost:8080/docs.
The container port remains 8000, matching `WEBSITES_PORT` in `main.tf`.
Port 3333, used by the local Python development command, falls within a Windows
reserved range on the machine used for verification, so Docker defaults to 8000.
When running the sender directly in local Python against Docker, pass
`--url http://localhost:8000/v1/chunks`.

## Run the dataset replay in Docker

The `demo` profile starts C1 and the existing chunk sender with one command:

```bash
docker compose --profile demo up --build
```

The sender waits for C1's health check, then sends year 3 of the committed
`predictive_maintenance_data.parquet`, one chunk per machine per day, with a
five-second interval between days. It uses
`http://validation-service:8000/v1/chunks` over the Compose network. `localhost`
inside a container refers to that container itself.

The sender exits when replay finishes; the API stays running. The replay does
not train a model or use C2/C3 labels. To send only the first day (20 machines)
to a running C1 API:

```bash
docker compose run --build --rm chunk-sender --url http://validation-service:8000/v1/chunks --days 1 --interval 0
```

Each line should end with `records -> 200`. The sender also accepts the filters
documented in [tools/README.md](../tools/README.md). When overriding the sender's
arguments, include `--url` as above, because its non-Docker default is localhost.
The dataset is included only in the replay image, keeping the API independent
of the test data.

## Verify the deployment

After starting C1, run the HTTP smoke check inside its container:

```bash
docker compose exec -T validation-service python tools/docker_smoke_test.py
```

It verifies health, processing records for multiple machines, imputation within
the correct machine, imputation flags, and rejection of invalid and empty chunks.
It exits unsuccessfully if a check fails. To check the published host port with
an existing local Python installation:

```bash
python tools/docker_smoke_test.py --url http://localhost:8000
```

Run the existing automated tests in a separate Linux image:

```bash
docker build --target test -t validation-service-tests .
docker run --rm validation-service-tests
```

The container workflow runs these tests, the Compose HTTP check and a one-day
dataset replay (checking all 20 machine chunks return HTTP 200) on pull
requests, pushes to main, version tags and manual runs. Publishing to GHCR waits
for these checks and runs only outside pull requests. The existing Azure
deployment follows a successful container publishing workflow on main. Registry
and Azure secrets must already be configured for remote publishing/deployment;
local Compose needs no secrets. A local Docker check does not verify the live
Azure deployment or its credentials.

## Build and run the API without Compose

```bash
docker build -t validation-service:local .
docker run --rm --init -p 8000:8000 validation-service:local
```

The default Dockerfile target is the API, so the existing `docker build .`
registry workflow produces a runnable service image. It runs as an unprivileged
user, writes logs to stdout/stderr, has an HTTP health check, and handles normal
container shutdown through Uvicorn. Compose also adds an init process and an
`unless-stopped` restart policy for the API.

The image uses Python 3.12 and uv 0.12.7 with `uv sync --locked`; a stale lock
fails the build instead of silently selecting new versions. The final API image
contains the installed package and production dependencies. Development tools,
the host `.venv`, Git history, `.env` files and Terraform secrets are excluded.
No architecture is forced: native builds use the host's supported Linux
architecture. This setup has been exercised on Docker Desktop's Linux/amd64
engine; other architectures depend on base-image and dependency wheel support.

## Scope and design references

N1 packages the currently implemented C1 path: schema validation, missing-value
detection and imputation, and the health endpoint. The replay container is a
development/demo client. C2 and C3 are independently owned services; their
implementations and C1 forwarding are not present in this repository. Full
C1-C2-C3 integration remains separate work, as do the other planned ML and API
capabilities. No placeholder downstream service is needed to start C1.

This follows the supplied lecture *Lec 8 - Deploying a Model*, slide 7: a Python
image, installed dependencies, packaged application, exposed port and a server
bound to `0.0.0.0`. Uvicorn serves the existing FastAPI ASGI app. Sprint 1 slides
27-29 specify FastAPI, reproducible dependencies with uv, Docker independent
deployment and Docker Compose single-command execution. The project description
sections 1.6 and 1.8.1 require independently deployable services and a deployment
pipeline.

Implementation references:
[uv's Docker guide](https://docs.astral.sh/uv/guides/integration/docker/),
[Compose profiles](https://docs.docker.com/compose/how-tos/profiles/) and
[health-based startup order](https://docs.docker.com/compose/how-tos/startup-order/).
