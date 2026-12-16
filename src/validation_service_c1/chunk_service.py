import logging

import polars as pl
from fastapi import HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError

from validation_service_c1.c2_schema import (
    DriftChunk,
    build_c2_requests,
)
from validation_service_c1.corrupted_measurements import detect_remove_and_impute
from validation_service_c1.db.database_connection import SessionLocal
from validation_service_c1.db.db_processed_readings import (
    map_processed_readings,
)
from validation_service_c1.db.save_processed_readings import (
    save_processed_readings,
)
from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.schema import SensorBatch

# Explicit schema so a sensor that is entirely null in a chunk still becomes
# Float64 (otherwise Polars infers a Null dtype and the median step breaks).
CHUNK_SCHEMA = {
    "timestamp": pl.Datetime,
    "machine_id": pl.String,
    "operating_mode": pl.String,
    **{sensor: pl.Float64 for sensor in SENSOR_DATA},
}

logger = logging.getLogger("uvicorn.error")


def send_to_c2(chunks: list[DriftChunk], request: Request) -> None:
    """Submit prepared chunks to the C2 forwarding worker.

    Args:
        chunks: Validated C2 payloads.
        request: Incoming FastAPI request.

    Returns:
        None.
    """
    # getattr: TestClient without a `with` block never runs the lifespan.
    forwarder = getattr(request.app.state, "forwarder", None)

    if forwarder is None:
        return

    try:
        for chunk in chunks:
            forwarder.submit(chunk)  # returns immediately
    except Exception:
        logger.exception("C2 payload submission failed")


def receive_chunk(batch: SensorBatch, request: Request) -> dict:

    model_version = "no model used"

    # M2: null corrupted (spike/frozen) readings, then impute all gaps
    try:
        rows = [record.model_dump() for record in batch.records]
        df = pl.DataFrame(rows, schema=CHUNK_SCHEMA)
        final_data_frame = detect_remove_and_impute(df)  # M2

    except Exception as exc:
        # FAILURE 2 (500): the data was valid, but processing it crashed.
        logger.exception("M2 imputation failed")

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "failed",
                "stage": "imputation (M2)",
                "message": ("Chunk was valid, but imputing missing values failed."),
                "error": f"{type(exc).__name__}: {exc}",
            },
        ) from exc
    # SUCCESS: validated and imputed.

    # M7: Predict the model on the final_data_frame
    try:
        model = getattr(request.app.state, "model", None)
        if model is not None:
            final_data_frame = model.detector.detect(final_data_frame)
            model_version = f"{model.name}-v{model.version}"
        else:
            logger.warning("No unusual-condition model loaded; C2 labels are placeholders")
    except Exception as exc:
        # FAILURE 3 (500): the model failed to predict on the data
        logger.exception("Model failed to predict")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "failed",
                "stage": "model prediction (M7)",
                "message": ("The model failed to predict on the data"),
                "error": f"{type(exc).__name__}: {exc}",
            },
        ) from exc

    still_null = final_data_frame.select(SENSOR_DATA).null_count().row(0, named=True)

    # Prepare C2 payloads.
    chunks: list[DriftChunk] = []

    try:
        chunks = build_c2_requests(final_data_frame, model_version=model_version)

    except Exception:
        # Processed readings must still be stored if payload building fails.
        logger.exception("C2 payload build failed (stage: payload build)")

    # F5: Store processed readings only when the database is configured.
    if SessionLocal is not None:
        try:
            processed_readings = map_processed_readings(final_data_frame, chunks)

            save_processed_readings(processed_readings)

            logger.info(
                "Database persistence completed for %s processed readings",
                len(processed_readings),
            )

        except SQLAlchemyError:
            # A database failure must not interrupt the predictive
            # maintenance pipeline. Log the failure and continue
            # forwarding the processed readings to C2.
            logger.exception("Failed to store processed readings in PostgreSQL. Continuing with forwarding to C2.")

        except Exception as exc:
            logger.exception("Failed to map processed readings")

            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "status": "failed",
                    "stage": "database mapping (F5)",
                    "message": "Processed readings could not be mapped.",
                },
            ) from exc

    else:
        # Allow C1 to continue processing when no database is configured.
        logger.warning("Database is not configured. Skipping persistence of processed readings.")

    # Forward to C2 after successful persistence, or when
    # database persistence is disabled.
    send_to_c2(chunks, request)

    return {
        "status": "success",
        "message": (f"Chunk validated and imputed: {len(batch.records)} record(s)."),
        "accepted": len(batch.records),
        "machines": sorted({r.machine_id for r in batch.records}),
        # Number of values M2 filled in per sensor.
        "imputed_per_sensor": {
            sensor: int(final_data_frame[f"{sensor}_imputed"].sum()) - still_null[sensor] for sensor in SENSOR_DATA
        },
        # Gaps M2 could not fill.
        "still_null": still_null,
        "records": final_data_frame.to_dicts(),
    }
