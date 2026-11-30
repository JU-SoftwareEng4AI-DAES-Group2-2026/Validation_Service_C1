"""Tests for the per-machine C2 request builder (CONT-02 to CONT-07, TEST-01).

Every end-to-end test drives a chunk through the real path: SensorBatch ->
service.process_chunk -> build_c2_requests. Each test builds its own inputs, so
the tests share no mutable state and pass in any order.
"""

from validation_service_c1.c2_contract import C2Request, build_c2_requests
from validation_service_c1.schema import SensorBatch
from validation_service_c1.service import process_chunk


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


def test_multi_machine_chunk_becomes_one_validated_request_per_machine():
    """CONT-02/03/05/06: one payload per machine, chunk_id outside the body."""
    payloads = build(
        [
            make_record("2014-01-14T10:00:00", machine_id="M002"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
            make_record("2014-01-14T11:00:00", machine_id="M001", temperature=None),
            make_record("2014-01-14T09:00:00", machine_id="M002"),
        ]
    )

    assert [p.request.machine_id for p in payloads] == ["M001", "M002"]
    assert [p.chunk_id for p in payloads] == [
        "M001-2014-01-14T10:00:00Z",
        "M002-2014-01-14T09:00:00Z",
    ]
    for payload in payloads:
        assert list(payload.body) == ["machine_id", "sensor_readings"]
        assert "chunk_id" not in payload.body
        assert C2Request.model_validate(payload.body) == payload.request

    m001 = payloads[0].body["sensor_readings"]
    assert [r["timestamp"] for r in m001] == [
        "2014-01-14T10:00:00Z",
        "2014-01-14T11:00:00Z",
    ]
    assert m001[1]["temperature"] == 70.0
    assert m001[1]["flags"] == {"temperature": ["missing_value"]}
    assert m001[0]["flags"] == {}
    assert all(r["flags"] == {} for r in payloads[1].body["sensor_readings"])
