"""Chunk processing without any web framework.

Builds the chunk frame, runs M2 imputation and assembles the response summary, so
the HTTP route stays thin and the imputed frame is reusable by later steps.
"""

import logging
from dataclasses import dataclass

import polars as pl

from .detect_and_impute import SENSOR_DATA, detect_and_impute
from .schema import SensorBatch

logger = logging.getLogger("uvicorn.error")

# Explicit schema so a sensor that is entirely null in a chunk still becomes
# Float64 (otherwise Polars infers a Null dtype and the median step breaks).
CHUNK_SCHEMA = {
    "timestamp": pl.Datetime,
    "machine_id": pl.String,
    "operating_mode": pl.String,
    **{sensor: pl.Float64 for sensor in SENSOR_DATA},
}


@dataclass(frozen=True)
class ChunkResult:
    """Outcome of processing one chunk.

    Attributes:
        response: The 200 response body, exactly as the endpoint returns it.
        imputed: The detect_and_impute output frame, for downstream payload building.
    """

    response: dict
    imputed: pl.DataFrame


class ChunkProcessingError(Exception):
    """The chunk was valid, but processing it failed (maps to HTTP 500)."""

    def __init__(self, detail: dict):
        super().__init__(detail["error"])
        self.detail = detail


def process_chunk(batch: SensorBatch) -> ChunkResult:
    """Impute missing values in a validated chunk and summarise the result.

    Args:
        batch: A chunk that already passed SensorBatch validation.

    Returns:
        The response body and the imputed frame.

    Raises:
        ChunkProcessingError: If building the frame or imputation crashes.
    """
    try:
        rows = [record.model_dump() for record in batch.records]
        df = pl.DataFrame(rows, schema=CHUNK_SCHEMA)
        imputed = detect_and_impute(df)  # M2
    except Exception as exc:
        # FAILURE (500): the data was valid, but processing it crashed.
        logger.exception("M2 imputation failed")
        raise ChunkProcessingError(
            {
                "status": "failed",
                "stage": "imputation (M2)",
                "message": "Chunk was valid, but imputing missing values failed.",
                "error": f"{type(exc).__name__}: {exc}",
            }
        ) from exc

    # SUCCESS: validated and imputed.
    still_null = imputed.select(SENSOR_DATA).null_count().row(0, named=True)
    response = {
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
    return ChunkResult(response=response, imputed=imputed)
