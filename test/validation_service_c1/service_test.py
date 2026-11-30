"""Tests for service.process_chunk (chunk processing without any web framework).

HTTP behaviour (status codes, 422 shape) is covered by receive_chunks_test.py and the
golden test; here the function is called directly with a validated SensorBatch.
"""

import dataclasses

import polars as pl
import pytest

from validation_service_c1 import service
from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.schema import SensorBatch


def make_record(hour=0, machine_id="M001", mode="NORMAL", **overrides):
    """Build one valid raw reading. Pass e.g. temperature=None to override a field."""
    record = {
        "timestamp": f"2014-01-14T{hour:02d}:00:00",
        "machine_id": machine_id,
        "operating_mode": mode,
        "temperature": 70.0,
        "vibration": 0.3,
        "pressure": 5.0,
        "rpm": 1500.0,
        "power": 12.0,
    }
    record.update(overrides)
    return record


def make_batch(*records):
    """Validate raw records into a SensorBatch."""
    return SensorBatch.model_validate({"records": list(records)})


def test_valid_batch_returns_response_and_imputed_frame():
    """The response keeps today's key order and the frame has an imputed flag per sensor."""
    result = service.process_chunk(make_batch(make_record(0), make_record(1)))

    assert list(result.response) == [
        "status",
        "message",
        "accepted",
        "machines",
        "imputed_per_sensor",
        "still_null",
        "records",
    ]
    assert result.response["accepted"] == 2
    for sensor in SENSOR_DATA:
        assert f"{sensor}_imputed" in result.imputed.columns


def test_chunk_result_is_frozen():
    """Assigning to a ChunkResult field raises FrozenInstanceError."""
    result = service.process_chunk(make_batch(make_record(0)))
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.response = {}  # ty: ignore[invalid-assignment]


def test_imputer_crash_raises_chunk_processing_error(monkeypatch):
    """An M2 crash becomes ChunkProcessingError carrying the four-key 500 detail."""
    boom = RuntimeError("imputer exploded")

    def exploding_imputer(df):
        raise boom

    monkeypatch.setattr(service, "detect_and_impute", exploding_imputer)

    with pytest.raises(service.ChunkProcessingError) as excinfo:
        service.process_chunk(make_batch(make_record(0)))

    assert excinfo.value.detail == {
        "status": "failed",
        "stage": "imputation (M2)",
        "message": "Chunk was valid, but imputing missing values failed.",
        "error": "RuntimeError: imputer exploded",
    }
    assert excinfo.value.__cause__ is boom


def test_timestamp_dtype_is_naive_datetime():
    """The chunk schema and the imputed frame use a naive datetime (no time zone)."""
    assert service.CHUNK_SCHEMA["timestamp"] == pl.Datetime
    result = service.process_chunk(make_batch(make_record(0)))
    dtype = result.imputed.schema["timestamp"]
    assert isinstance(dtype, pl.Datetime)
    assert dtype.time_zone is None


def test_sensor_null_for_whole_chunk_stays_null():
    """A sensor with no reading in the chunk stays null and is counted in still_null."""
    result = service.process_chunk(
        make_batch(make_record(0, temperature=None), make_record(1, temperature=None))
    )
    assert result.imputed["temperature"].null_count() == 2
    assert result.response["still_null"]["temperature"] == 2
