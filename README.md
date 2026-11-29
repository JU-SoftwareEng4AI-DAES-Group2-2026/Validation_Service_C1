# System Architecture

@startuml
Alice->Bob : Hello
return ok
@enduml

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
