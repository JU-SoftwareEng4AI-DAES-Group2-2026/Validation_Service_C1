"""Tests for the v2 per-machine C2 request builder (CONT2-04).

Every end-to-end test drives a chunk through the real path: SensorBatch ->
service.process_chunk -> build_c2_requests. Each test builds its own inputs, so
the tests share no mutable state and pass in any order.
"""

from datetime import datetime
from pathlib import Path

import jsonschema
import polars as pl
import yaml
from jsonschema.protocols import Validator

from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import build_c2_requests
from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.schema import SensorBatch
from validation_service_c1.service import CHUNK_SCHEMA, process_chunk

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "docs" / "c2-openapi.yaml"

REQUEST_KEYS = [
    "schema_version",
    "chunk_id",
    "machine_id",
    "model_version",
    "data_drift",
    "readings",
]
READING_KEYS = [
    "timestamp",
    "operating_mode",
    "temperature",
    "vibration",
    "pressure",
    "rpm",
    "power",
    "unusual_operating_condition",
    "quality_flags",
]


def spec_validator() -> Validator:
    """Return a validator for components.schemas.MachineDataRequest of the spec."""
    spec = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(
        {
            "$ref": "#/components/schemas/MachineDataRequest",
            "components": spec["components"],
        }
    )


def make_record(timestamp, machine_id="M001", mode="NORMAL", **overrides):
    """Build one valid raw reading. Pass e.g. temperature=None to override a field."""
    record = {
        "timestamp": timestamp,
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


def build(records):
    """Run records through ingest validation, imputation and the builder."""
    batch = SensorBatch.model_validate({"records": records})
    return build_c2_requests(process_chunk(batch).imputed)


def frame(rows, extra_columns=None):
    """Build an imputed-style frame directly (for cases the API cannot produce).

    Each row is a dict; missing sensor keys become null and missing *_imputed
    keys become False.
    """
    schema = {
        **CHUNK_SCHEMA,
        **{f"{sensor}_imputed": pl.Boolean for sensor in SENSOR_DATA},
        **(extra_columns or {}),
    }
    filled = [{column: row.get(column) for column in schema} for row in rows]
    for row in filled:
        for sensor in SENSOR_DATA:
            if row[f"{sensor}_imputed"] is None:
                row[f"{sensor}_imputed"] = False
    return pl.DataFrame(filled, schema=schema)


def direct_row(timestamp, machine_id="M001", **overrides):
    """One fully observed row for `frame`, with every *_imputed flag False."""
    row = {
        "timestamp": datetime.fromisoformat(timestamp),
        "machine_id": machine_id,
        "operating_mode": "NORMAL",
        "temperature": 70.0,
        "vibration": 0.3,
        "pressure": 5.0,
        "rpm": 1500.0,
        "power": 12.0,
    }
    row.update(overrides)
    return row


def test_multi_machine_chunk_becomes_one_spec_valid_v2_request_per_machine():
    """CONT2-04, D-03 to D-08, D-10: one filled-in v2 request per machine."""
    requests = build(
        [
            make_record("2014-01-14T10:00:00", machine_id="M002"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
            make_record("2014-01-14T11:00:00", machine_id="M001", temperature=None),
            make_record("2014-01-14T09:00:00", machine_id="M002"),
            make_record("2014-01-14T10:00:00", machine_id="M003", pressure=None),
        ]
    )

    assert [r.machine_id for r in requests] == ["M001", "M002", "M003"]
    assert [r.chunk_id for r in requests] == [
        "M001-2014-01-14T10:00:00Z",
        "M002-2014-01-14T09:00:00Z",
        "M003-2014-01-14T10:00:00Z",
    ]
    validator = spec_validator()
    for request in requests:
        body = request.model_dump(mode="json")
        assert list(body) == REQUEST_KEYS
        assert body["chunk_id"] == request.chunk_id
        assert body["schema_version"] == "1.0"
        assert body["model_version"] == "c1-unusual-condition"
        assert body["data_drift"] == {"detected": False, "sensors": [], "since": None}
        assert all(list(r) == READING_KEYS for r in body["readings"])
        validator.validate(body)
        assert MachineDataRequest.model_validate(body) == request

    m001 = requests[0].model_dump(mode="json")["readings"]
    assert m001[0]["quality_flags"] == []
    assert m001[0]["unusual_operating_condition"] is False
    assert m001[1]["temperature"] == 70.0
    assert m001[1]["quality_flags"] == [
        {
            "sensor": "temperature",
            "issue": "missing_value",
            "action": "imputed",
            "original_value": None,
        }
    ]
    assert m001[1]["unusual_operating_condition"] is None

    m003 = requests[2].model_dump(mode="json")["readings"][0]
    assert m003["pressure"] is None
    assert m003["quality_flags"] == [
        {
            "sensor": "pressure",
            "issue": "missing_value",
            "action": "left_missing",
            "original_value": None,
        }
    ]
    assert m003["unusual_operating_condition"] is None
