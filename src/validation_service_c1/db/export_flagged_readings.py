from datetime import datetime

import polars as pl
from sqlalchemy import text

from validation_service_c1.db.database_connection import get_engine


def export_unusual_readings(
    start_time: datetime,
    end_time: datetime,
) -> pl.DataFrame:
    """Retrieve unusual sensor readings for review and retraining.

    Joins processed readings with the original dataset and
    retrieves readings flagged as unusual within the selected
    time period.

    Args:
        start_time: Start of the selected period (inclusive).
        end_time: End of the selected period (exclusive).

    Returns:
        A Polars DataFrame containing unusual readings,
        original sensor values and model information.

    Raises:
        ValueError: If the selected time period is invalid.
    """
    if start_time >= end_time:
        raise ValueError("start_time must be before end_time.")

    query = text("""
        SELECT
            s.machine_id,
            s.timestamp,
            s.operating_mode,
            s.temperature,
            s.vibration,
            s.pressure,
            s.rpm,
            s.power,
            s.concept_drift_active,
            p.unusual_operating_condition,
            p.quality_flags,
            p.model_version
        FROM sensor_readings AS s
        INNER JOIN processed_readings AS p
            ON s.machine_id = p.machine_id
            AND s.timestamp = p.timestamp
        WHERE p.unusual_operating_condition IS TRUE
            AND s.timestamp >= :start_time
            AND s.timestamp < :end_time
        ORDER BY s.timestamp, s.machine_id, p.model_version
    """)

    with get_engine().connect() as connection:
        df = pl.read_database(
            query=query,
            connection=connection,
            execute_options={
                "parameters": {
                    "start_time": start_time,
                    "end_time": end_time,
                }
            },
        )

    return df


if __name__ == "__main__":
    df = export_unusual_readings(
        start_time=datetime(2014, 1, 14),
        end_time=datetime(2015, 1, 13),
    )

    print(f"Unusual readings: {df.height}")

    if not df.is_empty():
        df.write_parquet("unusual_readings.parquet")
        print("Unusual readings exported successfully.")
    else:
        print("No unusual readings found.")
