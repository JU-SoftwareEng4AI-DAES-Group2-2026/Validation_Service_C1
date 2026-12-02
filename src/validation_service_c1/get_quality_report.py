"""Provide the GET endpoint for sensor data quality reports.

The module handles quality report requests, validates request
parameters, retrieves processed sensor readings and returns
aggregated quality metrics and optional detailed quality issues.
"""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status

from .processed_readings_repository import (
    ProcessedReadingsRepository,
    RepositoryUnavailableError,
)
from .quality_report import generate_quality_report
from .schema import QualityReport

logger = logging.getLogger("uvicorn.error")

router = APIRouter()


@router.get("/v1/quality-report", response_model=QualityReport)
def get_quality_report(
    machine_id: str = Query(min_length=1),
    start_time: datetime = Query(),
    end_time: datetime = Query(),
    model_version: str = Query(min_length=1),
    include_details: bool = Query(default=True),
    repository: ProcessedReadingsRepository = Depends(ProcessedReadingsRepository),
) -> QualityReport:
    """Generate a quality report for a selected machine and time period.

    The endpoint validates request parameters, retrieves previously
    processed sensor readings and generates a quality report containing
    aggregated statistics and optional individual quality issues.

    Args:
        machine_id: Identifier of the selected machine.
        start_time: Beginning of the selected time period, inclusive.
        end_time: End of the selected time period, exclusive.
        model_version: Version of the ML model associated with
            the processed readings.
        include_details: Whether to include individual quality
            issues in the report.
        repository: Repository used to retrieve processed readings.

    Returns:
        A QualityReport object containing aggregated quality
        metrics and optional detailed quality issues.

    Raises:
        HTTPException: If the time period is invalid, no processed
            readings are found or the repository is unavailable.
    """
    # Ensure timestamps contain timezone information.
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

    # Retrieve previously processed sensor readings.
    try:
        readings = repository.get_processed_readings(
            machine_id=machine_id,
            start_time=start_time,
            end_time=end_time,
            model_version=model_version,
        )

    except RepositoryUnavailableError as exc:
        logger.warning("Processed readings repository unavailable")

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Processed readings are currently unavailable.",
        ) from exc

    # Check whether processed readings are available.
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
        model_version=model_version,
        include_details=include_details,
    )
