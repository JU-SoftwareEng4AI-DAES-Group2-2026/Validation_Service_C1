"""Load the predictive maintenance dataset into PostgreSQL."""

from pathlib import Path

import polars as pl
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from validation_service_c1.db.database_connection import engine
from validation_service_c1.db.database_schema import SensorReading


DATASET_PATH = (
    Path(__file__).resolve().parents[2] / "predictive_maintenance_data.parquet"
)

BATCH_SIZE = 5000
EXPECTED_ROWS = 525600


def seed_database() -> None:
    """Populate the sensor_readings table with the original dataset.

    Read the Parquet dataset and insert sensor readings into
    PostgreSQL in batches. Skip existing records to prevent
    duplicate entries when the script is executed multiple times.

    Returns:
        None
    """
    df = pl.read_parquet(DATASET_PATH)

    print(f"Dataset rows: {df.height}")

    if df.height != EXPECTED_ROWS:
        raise ValueError(f"Expected {EXPECTED_ROWS} rows, found {df.height}.")

    statement = insert(SensorReading).on_conflict_do_nothing(
        index_elements=["machine_id", "timestamp"]
    )

    with engine.begin() as connection:
        for batch in df.iter_slices(n_rows=BATCH_SIZE):
            connection.execute(statement, batch.to_dicts())

        row_count = connection.execute(
            select(func.count()).select_from(SensorReading)
        ).scalar_one()

        if row_count != EXPECTED_ROWS:
            raise ValueError(
                f"Expected {EXPECTED_ROWS} database rows, found {row_count}."
            )

    print("Database seeding completed successfully.")
    print(f"Total database rows: {row_count}")


if __name__ == "__main__":
    seed_database()
