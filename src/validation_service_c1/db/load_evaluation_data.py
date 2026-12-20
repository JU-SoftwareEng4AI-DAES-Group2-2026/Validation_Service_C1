import polars as pl
from sqlalchemy import text

from validation_service_c1.db.database_connection import get_engine


def load_evaluation_data() -> pl.DataFrame:
    """Load original and processed sensor readings for evaluation.

    Joins sensor_readings and processed_readings using
    machine_id and timestamp to compare original measurements,
    dataset labels and C1's processed results.

    Returns:
        A Polars DataFrame containing original sensor values,
        processed sensor values, dataset labels, quality flags
        and model information.
    """
    query = text("""
        SELECT
            s.machine_id,
            s.timestamp,
            s.operating_mode,

            s.temperature AS original_temperature,
            s.vibration AS original_vibration,
            s.pressure AS original_pressure,
            s.rpm AS original_rpm,
            s.power AS original_power,

            p.temperature AS processed_temperature,
            p.vibration AS processed_vibration,
            p.pressure AS processed_pressure,
            p.rpm AS processed_rpm,
            p.power AS processed_power,

            s.anomaly,
            s.anomaly_type,
            s.concept_drift_active,

            p.unusual_operating_condition,
            p.quality_flags,
            p.model_version

        FROM sensor_readings AS s
        INNER JOIN processed_readings AS p
            ON s.machine_id = p.machine_id
            AND s.timestamp = p.timestamp

        ORDER BY s.timestamp, s.machine_id, p.model_version
    """)

    with get_engine().connect() as connection:
        df = pl.read_database(
            query=query,
            connection=connection,
        )

    return df


if __name__ == "__main__":
    df = load_evaluation_data()

    print(f"Evaluation data rows: {df.height}")
    print(f"Evaluation data columns: {df.width}")
    print(df.head())
