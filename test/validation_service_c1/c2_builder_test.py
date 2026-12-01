"""Tests for the v2 per-machine C2 request builder (CONT2-04).

Every end-to-end test drives a chunk through the real path: SensorBatch ->
service.process_chunk -> build_c2_requests. Each test builds its own inputs, so
the tests share no mutable state and pass in any order.
"""

import re
from datetime import datetime
from pathlib import Path

import jsonschema
import polars as pl
import pytest
import yaml
from jsonschema.protocols import Validator
from pydantic import ValidationError

from validation_service_c1.c2_client.models import MachineDataRequest
from validation_service_c1.c2_contract import (
    MODEL_VERSION,
    PLACEHOLDER_UNUSUAL_OPERATING_CONDITION,
    SCHEMA_VERSION,
    build_c2_requests,
)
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


def bodies(requests):
    """Return the JSON bodies of requests, as they would go on the wire."""
    return [request.model_dump(mode="json") for request in requests]


def readings_of(request):
    """Return the reading bodies of one request."""
    return request.model_dump(mode="json")["readings"]


def test_builder_constants_hold_the_agreed_placeholder_values():
    """D-03, D-04: the three constants every request is built from."""
    assert SCHEMA_VERSION == "1.0"
    assert MODEL_VERSION == "c1-unusual-condition"
    assert PLACEHOLDER_UNUSUAL_OPERATING_CONDITION is False


def test_timestamp_spellings_of_one_instant_give_identical_bodies_and_chunk_id():
    """D-08, D-11: naive, Z and +02:00 spellings agree on body and chunk_id."""
    results = [
        build([make_record(spelling)])
        for spelling in (
            "2014-01-14T10:00:00",
            "2014-01-14T10:00:00Z",
            "2014-01-14T12:00:00+02:00",
        )
    ]

    assert all(len(requests) == 1 for requests in results)
    assert {requests[0].chunk_id for requests in results} == {
        "M001-2014-01-14T10:00:00Z"
    }
    assert bodies(results[0]) == bodies(results[1]) == bodies(results[2])


def test_fractional_seconds_are_kept_and_date_only_gets_midnight():
    """D-08: non-zero microseconds are kept, zero ones omitted, date-only works."""
    fractional = build([make_record("2014-01-14T10:00:00.5Z")])[0]
    date_only = build([make_record("2014-01-14")])[0]

    assert readings_of(fractional)[0]["timestamp"] == "2014-01-14T10:00:00.500000Z"
    assert readings_of(date_only)[0]["timestamp"] == "2014-01-14T00:00:00Z"
    assert date_only.chunk_id == "M001-2014-01-14T00:00:00Z"


def test_unsorted_chunk_is_ordered_by_machine_then_true_utc_instant():
    """CONT2-04: a +02:00 reading lands where its UTC instant belongs."""
    requests = build(
        [
            make_record("2014-01-14T11:00:00", machine_id="M002"),
            make_record("2014-01-14T13:00:00+02:00", machine_id="M001"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
            make_record("2014-01-14T09:00:00", machine_id="M002"),
        ]
    )

    assert [r.machine_id for r in requests] == ["M001", "M002"]
    stamps = [[r["timestamp"] for r in readings_of(q)] for q in requests]
    assert stamps == [
        ["2014-01-14T10:00:00Z", "2014-01-14T11:00:00Z"],
        ["2014-01-14T09:00:00Z", "2014-01-14T11:00:00Z"],
    ]


def test_same_timestamp_on_different_machines_gives_separate_requests():
    """D-10: readings of different machines are never merged."""
    requests = build(
        [
            make_record("2014-01-14T10:00:00", machine_id="M002"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
        ]
    )

    assert [r.machine_id for r in requests] == ["M001", "M002"]
    assert [len(r.readings) for r in requests] == [1, 1]


def test_empty_frame_gives_no_request_and_single_record_gives_one_reading():
    """CONT2-04: no chunk_id without a reading; one reading is enough."""
    assert build_c2_requests(frame([])) == []

    requests = build([make_record("2014-01-14T10:00:00", machine_id="M007")])

    assert len(requests) == 1
    assert len(requests[0].readings) == 1
    assert requests[0].chunk_id == "M007-2014-01-14T10:00:00Z"


def test_rebuilding_is_deterministic_and_leaves_the_input_frame_unchanged():
    """D-08: same chunk, same chunk_id and body; the builder is pure."""
    records = [
        make_record("2014-01-14T10:00:00", rpm=None),
        make_record("2014-01-14T11:00:00"),
    ]
    imputed = process_chunk(SensorBatch.model_validate({"records": records})).imputed
    before = imputed.clone()

    first = build_c2_requests(imputed)
    second = build_c2_requests(imputed)

    assert [r.chunk_id for r in first] == [r.chunk_id for r in second]
    assert bodies(first) == bodies(second)
    assert imputed.equals(before)


def test_chunks_starting_at_the_same_timestamp_share_a_chunk_id():
    """D-08: stated assumption 'same chunk_id means same content' (D-09c)."""
    short = build([make_record("2014-01-14T10:00:00")])[0]
    longer = build(
        [make_record("2014-01-14T10:00:00"), make_record("2014-01-14T11:00:00")]
    )[0]

    assert short.chunk_id == longer.chunk_id
    assert short.model_dump() != longer.model_dump()


def test_every_chunk_id_matches_the_pattern_and_the_body_chunk_id():
    """D-08, T-01-06: chunk_id holds only M, digits, '-', ':', '.', 'T', 'Z'."""
    pattern = re.compile(
        r"^M0(0[1-9]|1[0-9]|20)-\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"
    )
    requests = build(
        [
            make_record("2014-01-14T10:00:00.25Z", machine_id="M001"),
            make_record("2014-01-14T10:00:00", machine_id="M020"),
            make_record("2014-01-14", machine_id="M013"),
        ]
    )

    assert len(requests) == 3
    assert all(pattern.match(r.chunk_id) for r in requests)
    assert all(
        body["chunk_id"] == r.chunk_id for body, r in zip(bodies(requests), requests)
    )


def test_machine_level_null_is_left_missing_on_every_reading():
    """D-06: a sensor with no reading for the machine cannot be imputed."""
    requests = build(
        [
            make_record("2014-01-14T10:00:00", temperature=None),
            make_record("2014-01-14T11:00:00", temperature=None),
            make_record("2014-01-14T10:00:00", machine_id="M002", temperature=99.0),
        ]
    )

    readings = readings_of(requests[0])
    assert [r["temperature"] for r in readings] == [None, None]
    left_missing = [
        {
            "sensor": "temperature",
            "issue": "missing_value",
            "action": "left_missing",
            "original_value": None,
        }
    ]
    assert [r["quality_flags"] for r in readings] == [left_missing] * 2
    assert [r["unusual_operating_condition"] for r in readings] == [None, None]
    assert readings_of(requests[1])[0]["temperature"] == 99.0


def test_nan_rpm_is_sent_as_null_with_a_left_missing_flag():
    """D-06: NaN cannot arrive via the API but is still treated as missing."""
    requests = build_c2_requests(
        frame([direct_row("2014-01-14T10:00:00", rpm=float("nan"))])
    )

    reading = readings_of(requests[0])[0]
    assert reading["rpm"] is None
    assert reading["quality_flags"] == [
        {
            "sensor": "rpm",
            "issue": "missing_value",
            "action": "left_missing",
            "original_value": None,
        }
    ]


def test_reading_with_all_five_sensors_missing_has_five_nulls_and_five_flags():
    """D-06, D-07: an all-null reading is sent, flags in sensor order."""
    sensors = dict.fromkeys(SENSOR_DATA)
    requests = build([make_record("2014-01-14T10:00:00", **sensors)])

    reading = readings_of(requests[0])[0]
    assert [reading[sensor] for sensor in SENSOR_DATA] == [None] * 5
    assert [f["sensor"] for f in reading["quality_flags"]] == SENSOR_DATA
    assert {f["action"] for f in reading["quality_flags"]} == {"left_missing"}
    assert reading["unusual_operating_condition"] is None
    assert MachineDataRequest.model_validate(bodies(requests)[0]) == requests[0]


def test_imputed_value_equal_to_an_observed_value_is_still_flagged():
    """D-05: flags come from the *_imputed column, never from comparing values."""
    requests = build(
        [
            make_record("2014-01-14T09:00:00"),
            make_record("2014-01-14T10:00:00", temperature=None),
            make_record("2014-01-14T11:00:00"),
        ]
    )

    readings = readings_of(requests[0])
    assert [r["temperature"] for r in readings] == [70.0, 70.0, 70.0]
    assert [[f["action"] for f in r["quality_flags"]] for r in readings] == [
        [],
        ["imputed"],
        [],
    ]


def test_values_are_never_rounded_and_int_rpm_is_sent_as_float():
    """D-01: an imputed rpm of 1500.5 stays 1500.5; an int rpm 1500 becomes 1500.0."""
    imputed = build(
        [
            make_record("2014-01-14T09:00:00", rpm=1500.0),
            make_record("2014-01-14T10:00:00", rpm=None),
            make_record("2014-01-14T11:00:00", rpm=1501.0),
        ]
    )
    from_int = build([make_record("2014-01-14T10:00:00", rpm=1500)])

    assert readings_of(imputed[0])[1]["rpm"] == 1500.5
    rpm = readings_of(from_int[0])[0]["rpm"]
    assert rpm == 1500.0
    assert isinstance(rpm, float)


def test_overload_operating_mode_passes_through_unchanged():
    """D-06: OVERLOAD is sent as-is."""
    requests = build([make_record("2014-01-14T10:00:00", mode="OVERLOAD")])

    assert readings_of(requests[0])[0]["operating_mode"] == "OVERLOAD"


def test_label_and_imputed_columns_never_leak_into_the_request():
    """M6: only the contract keys appear, in the contract order."""
    extras = {
        "anomaly": pl.Int64,
        "anomaly_type": pl.String,
        "concept_drift_active": pl.Boolean,
    }
    row = direct_row("2014-01-14T10:00:00")
    row.update(anomaly=1, anomaly_type="spike", concept_drift_active=True)
    requests = build_c2_requests(frame([row], extra_columns=extras))

    body = bodies(requests)[0]
    assert list(body) == REQUEST_KEYS
    assert list(body["readings"][0]) == READING_KEYS


def test_quality_flags_follow_sensor_order_with_at_most_one_flag_per_sensor():
    """D-07: power and temperature imputed -> temperature first; one flag each."""
    requests = build_c2_requests(
        frame(
            [
                direct_row(
                    "2014-01-14T10:00:00",
                    power_imputed=True,
                    temperature_imputed=True,
                    # A null that is also marked imputed still gets one flag.
                    rpm=None,
                    rpm_imputed=True,
                )
            ]
        )
    )

    flags = readings_of(requests[0])[0]["quality_flags"]
    assert [(f["sensor"], f["action"]) for f in flags] == [
        ("temperature", "imputed"),
        ("rpm", "left_missing"),
        ("power", "imputed"),
    ]


def test_only_missing_value_issues_are_emitted_and_original_value_is_null():
    """D-07, T-01.1-09: a mixed chunk produces no other issue or action."""
    mixed = build(
        [
            make_record("2014-01-14T09:00:00"),
            make_record("2014-01-14T10:00:00", rpm=None),
            make_record("2014-01-14T11:00:00", temperature=None, power=None),
            make_record("2014-01-14T09:00:00", machine_id="M002", pressure=None),
        ]
    )
    nan = build_c2_requests(
        frame([direct_row("2014-01-14T10:00:00", vibration=float("nan"))])
    )

    flags = [
        flag
        for request in [*mixed, *nan]
        for reading in readings_of(request)
        for flag in reading["quality_flags"]
    ]
    assert flags
    assert {f["issue"] for f in flags} == {"missing_value"}
    assert {f["action"] for f in flags} <= {"imputed", "left_missing"}
    assert {f["original_value"] for f in flags} == {None}


@pytest.mark.parametrize("sensor", SENSOR_DATA)
def test_frame_without_an_imputed_flag_column_is_rejected(sensor):
    """D-05: a missing <sensor>_imputed column fails loudly, never unflagged."""
    imputed = frame([direct_row("2014-01-14T10:00:00")]).drop(f"{sensor}_imputed")

    with pytest.raises(ValueError, match=f"{sensor}_imputed"):
        build_c2_requests(imputed)


@pytest.mark.parametrize("sensor", SENSOR_DATA)
def test_frame_with_a_null_imputed_flag_is_rejected(sensor):
    """D-05: a null flag is falsy and would send an imputed value as observed."""
    imputed = frame([direct_row("2014-01-14T10:00:00")]).with_columns(
        pl.lit(None, dtype=pl.Boolean).alias(f"{sensor}_imputed")
    )

    with pytest.raises(ValueError, match=rf"nulls.*{sensor}_imputed"):
        build_c2_requests(imputed)


@pytest.mark.parametrize("sensor", SENSOR_DATA)
def test_frame_with_a_non_boolean_imputed_flag_is_rejected(sensor):
    """D-05: the String "false" is truthy and would flag an observed value."""
    imputed = frame([direct_row("2014-01-14T10:00:00")]).with_columns(
        pl.lit("false").alias(f"{sensor}_imputed")
    )

    with pytest.raises(ValueError, match=rf"Boolean.*{sensor}_imputed"):
        build_c2_requests(imputed)


def test_every_request_carries_the_constants_and_its_own_no_drift_placeholder():
    """D-03, D-04: constants on every request; no DataDrift object is shared."""
    requests = build(
        [
            make_record("2014-01-14T10:00:00", machine_id="M001"),
            make_record("2014-01-14T10:00:00", machine_id="M002"),
        ]
    )

    assert len(requests) == 2
    for body in bodies(requests):
        assert body["schema_version"] == "1.0"
        assert body["model_version"] == "c1-unusual-condition"
        assert body["data_drift"] == {"detected": False, "sensors": [], "since": None}
    assert requests[0].data_drift is not requests[1].data_drift
    assert requests[0].data_drift.sensors is not requests[1].data_drift.sensors


def test_unusual_operating_condition_is_false_when_clean_and_null_when_flagged():
    """D-03: the placeholder verdict follows the presence of quality flags."""
    requests = build(
        [
            make_record("2014-01-14T09:00:00"),
            make_record("2014-01-14T10:00:00", rpm=None),
            make_record("2014-01-14T11:00:00", power=None),
            make_record("2014-01-14T12:00:00"),
        ]
    )

    readings = readings_of(requests[0])
    for reading in readings:
        flagged = bool(reading["quality_flags"])
        assert reading["unusual_operating_condition"] is (None if flagged else False)
    assert [bool(r["quality_flags"]) for r in readings] == [False, True, True, False]


def test_chunk_spanning_two_calendar_days_is_one_request_per_machine():
    """D-10: a request is per machine per chunk, never split by day."""
    requests = build(
        [
            make_record("2014-01-15T01:00:00"),
            make_record("2014-01-14T23:00:00"),
            make_record("2014-01-14T22:00:00"),
            make_record("2014-01-15T00:00:00", machine_id="M002"),
        ]
    )

    assert [r.machine_id for r in requests] == ["M001", "M002"]
    assert [r["timestamp"] for r in readings_of(requests[0])] == [
        "2014-01-14T22:00:00Z",
        "2014-01-14T23:00:00Z",
        "2014-01-15T01:00:00Z",
    ]
    assert requests[0].chunk_id == "M001-2014-01-14T22:00:00Z"


def test_infinite_sensor_value_fails_loudly():
    """Phase 1 IN-03: inf is not sanitised; the model rejects it."""
    with pytest.raises(ValidationError):
        build_c2_requests(frame([direct_row("2014-01-14T10:00:00", rpm=float("inf"))]))


def test_every_request_of_a_mixed_chunk_is_spec_valid_and_round_trips():
    """CONT2-04: spec check (jsonschema) and model round trip agree."""
    requests = build(
        [
            make_record("2014-01-14T09:00:00"),
            make_record("2014-01-14T10:00:00", rpm=None),
            make_record("2014-01-14T11:00:00", temperature=None, mode="OVERLOAD"),
            make_record("2014-01-14T09:00:00", machine_id="M002", pressure=None),
            make_record(
                "2014-01-14T10:00:00", machine_id="M003", **dict.fromkeys(SENSOR_DATA)
            ),
        ]
    )

    validator = spec_validator()
    assert len(requests) == 3
    for request, body in zip(requests, bodies(requests)):
        validator.validate(body)
        assert MachineDataRequest.model_validate(body) == request
