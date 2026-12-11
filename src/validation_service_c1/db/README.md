1. Start PostgreSQL:
Start the PostgreSQL container:

docker compose up -d db

Verify that the database container is running:

docker compose ps

PostgreSQL uses a persistent Docker volume named postgres_data to retain data across container restarts.

2. Create Database Tables (Alembic migrations)

The tables are defined as SQLModel models in database_schema.py. Alembic migrations in db/migrations/versions/ create and change them.

Bring the database up to date:

uv run --env-file .env python -m validation_service_c1.db.migrate

The command applies every migration the database does not have yet and records the current revision in the alembic_version table. Running it again changes nothing. The C1 container runs it on every start, before uvicorn, in Compose and on Azure.

A database created earlier with the old create_tables.py already has the tables, so the first migration would fail with "table already exists". Mark it as migrated once instead:

uv run --env-file .env alembic stamp head

Changing a model:

1. Edit the model in database_schema.py.
2. Generate a migration from the difference between the models and the database:

   uv run --env-file .env alembic revision --autogenerate -m "add column x"

3. Read the generated file in db/migrations/versions/ and fix it. Autogenerate does not detect renames (it writes a drop plus an add), and server defaults are rendered for the database it ran against. Use sa.false() and sa.func.now() so they work on PostgreSQL and SQLite.
4. Apply it: uv run --env-file .env alembic upgrade head

Other useful commands (run from the repository root; alembic.ini reads DATABASE_URL):

uv run --env-file .env alembic current             # revision of the database
uv run --env-file .env alembic history             # all migrations
uv run --env-file .env alembic downgrade -1        # undo the last migration
uv run --env-file .env alembic upgrade head --sql  # print the SQL, run nothing

test/validation_service_c1/migrations_test.py fails when a model changes without a migration, so CI catches a forgotten migration.

3. Seed the Database

Load the predictive maintenance dataset into PostgreSQL:

uv run --env-file .env python src/scripts/seed_db.py

The seed script:

Reads the Parquet dataset using Polars.

Inserts readings into PostgreSQL in batches of 5,000.

Prevents duplicate records using the composite primary key.

Validates the total number of stored readings.

Expected output:

Dataset rows: 525600
Database seeding completed successfully.
Total database rows: 525600

The seed script can be executed multiple times without creating duplicate records.

4. Start the Validation Service

Build the Docker images:

docker compose --profile demo build

Start PostgreSQL, MLflow and the C1 validation service:

docker compose up -d db mlflow validation-service

Verify that all services are healthy:

docker compose ps

The services are accessible locally at:

Service

Address

C1 API

http://localhost:8000

Swagger API documentation

http://localhost:8000/docs

MLflow

http://localhost:5000

PostgreSQL

localhost:5432

5. Run the Chunk Sender

The chunk sender retrieves year 3 sensor readings directly from PostgreSQL instead of reading the Parquet file.

Only the eight input columns required by C1 are retrieved. Dataset labels are not included in the API requests.

To send one day of sensor readings for a specific machine:

docker compose --profile demo run --rm --no-deps chunk-sender --url http://validation-service:8000/v1/chunks --machines M002 --days 1

To run the chunk sender locally:

uv run --env-file .env python tools/chunk_sender.py --url http://localhost:8000/v1/chunks --machines M002 --days 1

6. Processed Readings Storage

When C1 receives a chunk through POST /v1/chunks, the following operations are performed:

Validate the incoming sensor readings.

Process missing values and generate quality flags.

Prepare the C2 payload.

Map processed readings to SQLModel database models.

Store processed readings in PostgreSQL.

Submit the prepared payload to the C2 forwarding worker, if configured.

Processed readings are stored before forwarding to C2. Readings with unresolved missing values are also retained in the database.

If database persistence fails, the service returns HTTP 503.

7. Load Training Data

The load_training_data.py module retrieves years 1 and 2 from the sensor_readings table.

uv run --env-file .env python -m validation_service_c1.db.load_training_data

Expected number of readings:

350880

The function can also be used directly in a training notebook configured with DATABASE_URL:

from validation_service_c1.db.load_training_data import load_training_data

df = load_training_data()

The returned Polars DataFrame contains the eight sensor input columns and the concept_drift_active label.

8. Load Evaluation Data

The load_evaluation_data.py module joins original and processed readings using machine_id and timestamp.

uv run --env-file .env python -m validation_service_c1.db.load_evaluation_data

To retrieve evaluation data in a notebook:

from validation_service_c1.db.load_evaluation_data import load_evaluation_data

df = load_evaluation_data()

The returned dataset contains original and processed sensor values, dataset labels, quality flags, unusual operating condition results and model versions.

This supports model evaluation, inspection of data quality issues and comparison between model versions.

9. Export Unusual Readings

The export_flagged_readings.py module retrieves readings flagged as unusual within a selected time period.

from datetime import datetime

from validation_service_c1.db.export_flagged_readings import (
    export_unusual_readings,
)

df = export_unusual_readings(
    start_time=datetime(2014, 1, 14),
    end_time=datetime(2015, 1, 13),
)

df.write_parquet("unusual_readings.parquet")

The exported data can be reviewed and used to select suitable data for future model retraining.

Only readings where unusual_operating_condition is True are retrieved. The start time is inclusive, and the end time is exclusive.

The module can also be executed directly:

uv run --env-file .env python -m validation_service_c1.db.export_flagged_readings

10. Database Integration Tests

The tests do not need PostgreSQL. test/conftest.py points the service at a fresh in-memory SQLite database for every test, so no .env, test database or running container is required, locally or in CI.

Run the database tests:

uv run pytest test/validation_service_c1/database_integration_test.py -v

The tests verify:

Creation of both database tables.

Insertion and retrieval of sensor readings and processed readings.

Storage of JSON quality flags (JSONB on PostgreSQL, JSON on SQLite).

Duplicate readings (same machine, timestamp and model version) are ignored.

POST /v1/chunks stores every processed reading, and a database failure returns 503.

Readings are marked delivered_to_c2 only for the chunk that reached C2.

Each test starts with an empty database, so tests never affect each other.

SQLite does not catch PostgreSQL-only problems (for example JSONB operators or Postgres-specific SQL). The container workflow still creates the tables and seeds real data in PostgreSQL before the replay smoke test.
