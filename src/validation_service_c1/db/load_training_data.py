import polars as pl
from sqlalchemy import text

from validation_service_c1.db.database_connection import get_engine


def load_training_data() -> pl.DataFrame:
    """Load years 1 and 2 of sensor data from PostgreSQL.

    Retrieves historical sensor readings and drift labels
    required for model training and evaluation.

    Returns:
        A Polars DataFrame containing years 1 and 2
        of the dataset.
    """
    query = text("""
        SELECT
            timestamp,
            machine_id,
            operating_mode,
            temperature,
            vibration,
            pressure,
            rpm,
            power,
            concept_drift_active
        FROM sensor_readings
        WHERE timestamp < (
            SELECT MIN(timestamp) + INTERVAL '2 years'
            FROM sensor_readings
        )
        ORDER BY timestamp, machine_id
    """)

    with get_engine().connect() as connection:
        df = pl.read_database(
            query=query,
            connection=connection,
        )

    return df


if __name__ == "__main__":
    df = load_training_data()

    print(f"Training data rows: {df.height}")
    print(f"Training data columns: {df.width}")
    print(df.head())
