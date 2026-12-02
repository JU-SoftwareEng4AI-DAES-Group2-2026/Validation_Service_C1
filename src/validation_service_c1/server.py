import logging
from datetime import datetime
from typing import Annotated

import polars as pl
from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .detect_and_impute import SENSOR_DATA, detect_and_impute
from .quality_report import generate_quality_report
from .schema import QualityReport, SensorBatch

logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="C1 - Validation Service")

# Explicit schema so a sensor that is entirely null in a chunk still becomes
# Float64 (otherwise Polars infers a Null dtype and the median step breaks).
CHUNK_SCHEMA = {
    "timestamp": pl.Datetime,
    "machine_id": pl.String,
    "operating_mode": pl.String,
    **{sensor: pl.Float64 for sensor in SENSOR_DATA},
}


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """FAILURE 1 (422): the chunk does not match the schema, so M2 is never called.

    Turns FastAPI's raw error list into one readable line per problem, e.g.
    "record 1, field 'operating_mode': Input should be 'HIGH_LOAD', 'NORMAL', ..."
    """
    if request.url.path != "/v1/chunks":
        return await request_validation_exception_handler(request, exc)
    problems = []
    for err in exc.errors():
        loc = err["loc"]
        record_index = (
            loc[2]
            if len(loc) >= 3
            and loc[:2] == ("body", "records")
            and isinstance(loc[2], int)
            else None
        )
        field = loc[-1] if loc and isinstance(loc[-1], str) else "body"
        where = (
            f"record {record_index}, field '{field}'"
            if record_index is not None
            else f"'{field}'"
        )
        problems.append(
            {
                "record_index": record_index,
                "field": str(field),
                "error_type": err["type"],
                "problem": f"{where}: {err['msg']}",
            }
        )

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "status": "rejected",
            "stage": "validation",
            "message": f"Chunk rejected: {len(problems)} validation error(s). "
            "Nothing was passed to M2.",
            "errors": problems,
        },
    )


@app.post("/v1/chunks")
def receive_chunk(batch: SensorBatch) -> dict:
    """F1: accept a chunk, validate it, pass it to M2 to impute missing values.

    1. FastAPI validates the body against SensorBatch (failure -> 422 above).
    2. The valid chunk goes to M2 (failure -> 500 below).
    3. On success, returns a summary plus the imputed records.
    """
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
    return {
        "status": "success",
        "message": f"Chunk validated and imputed: {len(batch.records)} record(s).",
        "accepted": len(batch.records),
        "machines": sorted({r.machine_id for r in batch.records}),
        # Number of values M2 filled in per sensor (sum of the *_imputed flags).
        "imputed_per_sensor": {
            sensor: int(imputed[f"{sensor}_imputed"].sum()) - still_null[sensor]
            for sensor in SENSOR_DATA
        },
        # Gaps M2 could not fill (machine had no readings for that sensor in this chunk).
        "still_null": still_null,
        "records": imputed.to_dicts(),
    }


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ////////////////////////////////////////////////////////////////////////
# API endpoints for generating quality reports from previously processed readings.
# //////////////////////////////////////////////////////////////////////////////////


# This is a dummy function for the get_processed_readings function, which is not yet implemented.
# The responsibility of get_processed_readings() will be to retrieve those readings from PostgreSQL.
# Later, we can replace the temporary exception with the actual database query. During testing, we can mock this function
def get_processed_readings(
    machine_id: str,
    start_time: datetime,
    end_time: datetime,
) -> list[dict]:
    """Retrieve processed sensor readings for quality report generation.

    The function retrieves previously processed sensor readings
    for a selected machine, time period.

    Args:
        machine_id: Identifier of the selected machine.
        start_time: Beginning of the selected time period, inclusive.
        end_time: End of the selected time period, exclusive.


    Returns:
        A list of processed sensor readings.

    Raises:
        HTTPException: If processed readings cannot be retrieved
            because database integration is unavailable.
    """
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database integration is not available yet.",
    )


@app.get("/v1/quality-report", response_model=QualityReport)
def get_quality_report(
    machine_id: Annotated[str, Query(min_length=1)],
    start_time: datetime,
    end_time: datetime,
    include_details: bool = True,
) -> QualityReport:
    """Generate a quality report for a machine and selected time period.

    The endpoint validates the requested time period, retrieves
    previously processed sensor readings and generates a quality
    report containing aggregated metrics and optional individual
    quality issues.

    Args:
        machine_id: Identifier of the selected machine.
        start_time: Beginning of the selected time period, inclusive.
        end_time: End of the selected time period, exclusive.
        include_details: Whether to include individual quality issues.

    Returns:
        A QualityReport object containing aggregated quality
        metrics and optional detailed quality issues.

    Raises:
        HTTPException: If the time period is invalid, no matching
            readings are found or data retrieval is unavailable.
    """
    # Validate timezone information.
    if start_time.utcoffset() is None or end_time.utcoffset() is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start time and end time must include a timezone.",
        )

    # Validate the selected time period.
    if start_time >= end_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start time must be earlier than end time.",
        )

    # Retrieve processed readings.
    readings = get_processed_readings(
        machine_id=machine_id,
        start_time=start_time,
        end_time=end_time,
    )

    # Check whether matching readings exist.
    if not readings:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No processed readings found for the selected parameters.",
        )

    # Generate and return the quality report.
    return generate_quality_report(
        readings=readings,
        machine_id=machine_id,
        start_time=start_time,
        end_time=end_time,
        include_details=include_details,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "validation_service_c1.server:app",
        host="127.0.0.1",
        port=3333,
    )
