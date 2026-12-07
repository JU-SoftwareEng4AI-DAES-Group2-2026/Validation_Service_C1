# System Architecture

```mermaid
flowchart TB
    subgraph DS["Data source"]
        direction LR
        CSV[("Dataset CSV<br/>20 machines, 3 years")] --> Split["Chronological split<br/>Y1-Y2 train/val, Y3 test"]
        Split -- Y3 --> Replay["Replay script<br/>streams Y3 in chunks"]
    end

    subgraph OT["Offline training"]
        direction LR
        FE["Feature<br/>engineering (M1)"] --> CorrOff["Corrupted<br/>measurements (M3)<br/>frozen values, spikes"]
        CorrOff --> Train["Classifier model<br/>training (M4)"]
        Train --> Registry[("Model registry (N3)<br/>joblib + metadata<br/>MLflow")]
        Registry --> FinalTest["Final test (M5)<br/>Year 3 metrics"]
    end

    subgraph C1["C1 service (Docker container)"]
        direction TB
        subgraph PIPE["Ingest pipeline"]
            direction LR
            API["API layer<br/>FastAPI + Pydantic"] --> Val["Validation<br/>(F2)"]
            Val --> Missing["Missing values (M2)<br/>median per<br/>machine/chunk"]
            Missing --> Corr["Corrupted<br/>measurements (M3)<br/>frozen values, spikes"]
            Corr --> Unusual["Unusual<br/>conditions (M4)<br/>drift detection"]
            Unusual --> Log["Log data"]
            Corr --> Log
            Log --> C2Client["C2 client (F3)<br/>retry + queue"]
        end
        subgraph SUP["Endpoints and storage"]
            direction LR
            Monitor["Monitoring (N7)<br/>GET /health"]
            Meta["Model metadata (N3)<br/>GET /v1/model"]
            Report["Report builder (M6)<br/>GET /v1/quality-report"]
            Monitor ~~~ Meta ~~~ DB[("Database<br/>SQLite")] --> Report
            DB --> Drift["Data drift tool<br/>Evidently AI"]
        end
        PIPE -- "API serves endpoints,<br/>log data stored,<br/>drift result to C2 client" --> SUP
    end

    subgraph CICD["CI/CD"]
        direction LR
        Repo["GitHub repo<br/>uv, Ruff, pytest"] --> GHA["GitHub Actions<br/>lint, test, build image"]
        GHA --> GHCR[("Container registry<br/>GHCR")] --> Deploy["Deploy target<br/>Azure"]
    end

    subgraph DOWN["Downstream"]
        direction LR
        C2["C2<br/>Failure Prediction"] --> C3["C3<br/>Maintenance Planning"]
    end

    External["External callers<br/>C2, C3, team, dashboards"]

    DS -- "Y1-Y2 train,<br/>Y3 test set" --> OT
    DS -- "Y3 replay:<br/>POST /v1/chunks (F1)" --> C1
    OT -. "classifier (M4)" .-> C1
    External -- GET requests --> C1
    C1 -- POST cleaned data --> DOWN
    C1 -. deployed by .- CICD

    %% Colours of the original architecture diagram
    classDef box fill:#ffffff,stroke:#222222,color:#111111
    classDef outside fill:#e6e6e6,stroke:#555555,color:#111111
    class CSV,Split,Replay,FE,CorrOff,Train,Registry,FinalTest,API,Val,Missing,Corr,Unusual,Log,C2Client,Monitor,Meta,Report,DB,Drift,Repo,GHA,GHCR,Deploy box
    class External,C2,C3 outside
    style DS fill:#e3efff,stroke:#5b9bf0,color:#111111
    style OT fill:#f6dcfa,stroke:#d27fe6,color:#111111
    style C1 fill:#c9f5c9,stroke:#5ccf68,color:#111111
    style PIPE fill:#c9f5c9,stroke:#5ccf68,color:#111111
    style SUP fill:#c9f5c9,stroke:#5ccf68,color:#111111
    style CICD fill:#fff3d1,stroke:#f0c040,color:#111111
    style DOWN fill:#f2f2f2,stroke:#999999,color:#111111
```

# C1: Sensor Quality and Data Validation Service

Group 2 - Team 1 - Project Component 1.

## Run with Docker

With Docker Desktop running in Linux container mode, run from the repository root:

```bash
docker compose up --build --wait
```

Open the API documentation at http://localhost:8000/docs or check
http://localhost:8000/health. Docker installs Python and the locked dependencies
inside the image; no local Python or uv installation is needed.

To start the API and replay year 3 of the dataset together:

```bash
docker compose --profile demo up --build
```

Stop the services with `docker compose --profile demo down`.
See [Docker deployment and verification](docs/docker.md) for a short replay,
tests, port configuration, standalone images and troubleshooting.

The current processing path is JSON input validation followed by missing-value
detection and imputation. C2 forwarding, model information, quality reports and
the remaining ML capabilities are separate requirements still to be implemented.

## N8: Data drift monitoring and handling strategy

Run the standalone, database-independent monitor from the repository root:

```bash
uv run python -m tools.drift_check --end-date 2014-08-09
```

It compares a fixed training reference (January 14, 2012 to January 14, 2014)
and the previous adjacent seven-day window with the current seven-day window,
overall and per operating mode. Dates include their start and exclude their end.
The proposed frequency is once per simulated day; scheduling is not implemented.

Evidently computes normalized Wasserstein distance for each sensor with a 0.1
threshold, then flags dataset drift when at least 0.5 of the sensors drift.
Comparisons require a provisional 100 valid observations on each side; missing
or insufficient subsets are skipped. Existing corruption exclusion and complete,
finite-row filtering use history before each window's own cutoff. Local HTML/JSON
reports and sample/exclusion summaries are saved under `reports/drift_monitoring/`.

Historical checks detect the August 2, 2014 change, but the training baseline
also alerts in January and July. Increased temperature and RPM scores provide
additional evidence; a binary alert does not uniquely identify the August shift
or prove concept drift. Review affected sensors, modes, data quality and model
performance before deciding whether retraining and N3 model promotion are justified.

See [detailed N8 usage, evaluation, handling strategy and limitations](tools/README.md#drift_checkpy).
PostgreSQL integration and end-to-end verification remain pending
[issue #42](https://github.com/JU-SoftwareEng4AI-DAES-Group2-2026/Validation_Service_C1/issues/42).
Automatic retraining, C2 drift forwarding and database persistence of drift reports
are not implemented. The architecture diagram above is not evidence that these
N8 integrations are currently connected.

# Requirements

## C1: Sensor Quality and Data Validation Service

### Business Objective Operational

Decisions should not be based on
unreliable sensor measurements. The purpose of this service is to identify and
manage sensor quality issues before data is used by downstream services.

#### Required Machine Learning Functionality
This service must
include a machine learning component that evaluates incoming sensor data and
identifies potential quality problems.
The required capabilities are:
- Validate incoming sensor data
- Detect and impute missing values
- Detect corrupted measurements
- Detect unusual operating conditions and sensor drift
- Produce quality reports
The exact modeling approach is left to the team.

#### Required API Capabilities
The service should provide functionality for:

Inputs:
- POST chunks of data from different machines�
Outputs:
- POST to C2 to add cleaned data from one machine for fault prediction - GET quality report - GET model information
