from datetime import datetime

import polars as pl

from validation_service_c1.c2_schema import build_c2_requests
from validation_service_c1.detect_and_impute import detect_and_impute
from validation_service_c1.db.db_processed_readings import (
    map_processed_readings,
)
from validation_service_c1.db.save_processed_readings import (
    save_processed_readings,
)


def main() -> None:
    """Test mapping and storing processed sensor readings."""

    df = pl.DataFrame(
        {
            "machine_id": ["M001", "M001"],
            "timestamp": [
                datetime(2014, 1, 14, 10, 0),
                datetime(2014, 1, 14, 11, 0),
            ],
            "operating_mode": ["NORMAL", "NORMAL"],
            "temperature": [None, 75.0],
            "vibration": [2.5, 2.8],
            "pressure": [100.0, 102.0],
            "rpm": [1500.0, 1550.0],
            "power": [50.0, 52.0],
        }
    )

    # Step 1: Detect and impute missing values.
    imputed = detect_and_impute(df)

    print("Processed DataFrame:")
    print(imputed)

    # Step 2: Build C2 payloads without sending them.
    chunks = build_c2_requests(
        imputed,
        model_version="test-db-v1",
    )

    # Step 3: Map processed readings to database objects.
    readings = map_processed_readings(
        imputed,
        chunks,
        model_version="test-db-v1",
    )

    print(f"Mapped readings: {len(readings)}")

    # Step 4: Save processed readings to PostgreSQL.
    save_processed_readings(readings)

    print("Processed readings saved successfully.")


if __name__ == "__main__":
    main()
