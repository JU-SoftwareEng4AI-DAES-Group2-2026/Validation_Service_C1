import logging

import polars as pl
from fastapi import HTTPException, Request, status

from validation_service_c1.c2_schema import build_c2_requests
from validation_service_c1.detect_and_impute import SENSOR_DATA, detect_and_impute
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


def send_to_c2(imputed: pl.DataFrame, request: Request) -> None:
    """send to worker"""
    # getattr: TestClient without a `with` block never runs the lifespan.
    forwarder = getattr(request.app.state, "forwarder", None)
    if forwarder is None:
        return
    try:
        for chunk in build_c2_requests(imputed):
            forwarder.submit(chunk)  # returns immediately
    except Exception:
        # Policy: the chunk was accepted, so the client still gets 200.
        logger.exception("C2 payload build failed (stage: payload build)")


def receive_chunk(batch: SensorBatch, request: Request) -> dict:
    try:
        rows = [record.model_dump() for record in batch.records]
        df = pl.DataFrame(rows, schema=CHUNK_SCHEMA)
        imputed = detect_and_impute(df)  # M2
    except Exception as exc:
        # FAILURE 2 (500): the data was valid, but processing it crashed.
        logger.exception("M2 imputation failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "failed",
                "stage": "imputation (M2)",
                "message": "Chunk was valid, but imputing missing values failed.",
                "error": f"{type(exc).__name__}: {exc}",
            },
        )

    # SUCCESS: validated and imputed.
    still_null = imputed.select(SENSOR_DATA).null_count().row(0, named=True)

    send_to_c2(imputed, request)

    return {
        "status": "success",
        "message": f"Chunk validated and imputed: {len(batch.records)} record(s).",
        "accepted": len(batch.records),
        "machines": sorted({r.machine_id for r in batch.records}),
        # Number of values M2 filled in per sensor (sum of the *_imputed flags).
        "imputed_per_sensor": {
            sensor: int(imputed[f"{sensor}_imputed"].sum()) - still_null[sensor] for sensor in SENSOR_DATA
        },
        # Gaps M2 could not fill (machine had no readings for that sensor in this chunk).
        "still_null": still_null,
        "records": imputed.to_dicts(),
    }
