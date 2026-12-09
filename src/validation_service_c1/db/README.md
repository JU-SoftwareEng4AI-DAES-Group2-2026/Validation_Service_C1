1. Start PostgreSQL:
Start the PostgreSQL container:

docker compose up -d db

Verify that the database container is running:

docker compose ps

PostgreSQL uses a persistent Docker volume named postgres_data to retain data across container restarts.

2. Create Database Tables :

Initialise the database schema:

uv run --env-file .env python -m validation_service_c1.db.create_tables

This creates the sensor_readings and processed_readings tables using the SQLAlchemy models defined in database_schema.py.

The command creates missing tables without deleting existing data. Changes to existing table structures require separate schema updates.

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

Map processed readings to SQLAlchemy database models.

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

Database integration tests use a separate PostgreSQL database to avoid modifying the development dataset.

Create the test database:

docker compose exec db psql -U c1_service -d validation_c1 -c "CREATE DATABASE validation_c1_test;"

Add the following environment variable to .env:

TEST_DATABASE_URL=postgresql+psycopg://c1_service:your_password@127.0.0.1:5432/validation_c1_test

Run the integration tests:

uv run --env-file .env pytest test/validation_service_c1/database_integration_test.py -v

The tests verify:

Creation of both database tables.

Insertion and retrieval of processed readings.

Storage of JSON quality flags.

Retrieval using the composite primary key.

Storage of processing metadata and nullable unusual operating condition results.

Test transactions are rolled back after execution.


