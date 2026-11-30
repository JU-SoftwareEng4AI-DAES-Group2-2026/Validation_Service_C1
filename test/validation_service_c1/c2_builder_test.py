"""Tests for the per-machine C2 request builder (CONT-02 to CONT-07, TEST-01).

Every end-to-end test drives a chunk through the real path: SensorBatch ->
service.process_chunk -> build_c2_requests. Each test builds its own inputs, so
the tests share no mutable state and pass in any order.
"""

import re
from datetime import datetime

import polars as pl
import pytest

from validation_service_c1.c2_contract import C2Request, build_c2_requests
from validation_service_c1.detect_and_impute import SENSOR_DATA
from validation_service_c1.schema import SensorBatch
from validation_service_c1.service import CHUNK_SCHEMA, process_chunk

READING_KEYS = [
    "timestamp",
    "operating_mode",
    "temperature",
    "vibration",
    "pressure",
    "rpm",
    "power",
    "flags",
]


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
    assert [p.chunk_id.rsplit("-", 1)[0] for p in payloads] == [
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


def test_timestamp_spellings_of_one_instant_give_identical_bodies_and_chunk_id():
    """CONT-04, D-11: naive, Z and +02:00 spellings agree on body and chunk_id."""
    results = [
        build([make_record(spelling)])
        for spelling in (
            "2014-01-14T10:00:00",
            "2014-01-14T10:00:00Z",
            "2014-01-14T12:00:00+02:00",
        )
    ]

    assert all(len(payloads) == 1 for payloads in results)
    assert len({payloads[0].chunk_id for payloads in results}) == 1
    assert results[0][0].chunk_id.startswith("M001-2014-01-14T10:00:00Z-")
    bodies = [payloads[0].body for payloads in results]
    assert bodies[0] == bodies[1] == bodies[2]


def test_fractional_seconds_are_kept_and_date_only_gets_midnight():
    """CONT-04: non-zero microseconds are kept, zero ones omitted, date-only works."""
    fractional = build([make_record("2014-01-14T10:00:00.5Z")])[0]
    date_only = build([make_record("2014-01-14")])[0]

    assert fractional.body["sensor_readings"][0]["timestamp"] == (
        "2014-01-14T10:00:00.500000Z"
    )
    assert date_only.body["sensor_readings"][0]["timestamp"] == "2014-01-14T00:00:00Z"
    assert date_only.chunk_id.startswith("M001-2014-01-14T00:00:00Z-")


def test_unsorted_chunk_is_ordered_by_machine_then_true_utc_instant():
    """CONT-02, CONT-04: a +02:00 reading lands where its UTC instant belongs."""
    payloads = build(
        [
            make_record("2014-01-14T11:00:00", machine_id="M002"),
            make_record("2014-01-14T13:00:00+02:00", machine_id="M001"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
            make_record("2014-01-14T09:00:00", machine_id="M002"),
        ]
    )

    assert [p.request.machine_id for p in payloads] == ["M001", "M002"]
    stamps = [[r["timestamp"] for r in p.body["sensor_readings"]] for p in payloads]
    assert stamps == [
        ["2014-01-14T10:00:00Z", "2014-01-14T11:00:00Z"],
        ["2014-01-14T09:00:00Z", "2014-01-14T11:00:00Z"],
    ]


def test_same_timestamp_on_different_machines_gives_separate_payloads():
    """CONT-02: readings of different machines are never merged."""
    payloads = build(
        [
            make_record("2014-01-14T10:00:00", machine_id="M002"),
            make_record("2014-01-14T10:00:00", machine_id="M001"),
        ]
    )

    assert [p.request.machine_id for p in payloads] == ["M001", "M002"]
    assert [len(p.request.sensor_readings) for p in payloads] == [1, 1]


def test_empty_frame_gives_no_payload_and_single_record_gives_one_reading():
    """CONT-02, CONT-03: no chunk_id without a reading; one reading is enough."""
    assert build_c2_requests(frame([])) == []

    payloads = build([make_record("2014-01-14T10:00:00", machine_id="M007")])

    assert len(payloads) == 1
    assert len(payloads[0].request.sensor_readings) == 1
    assert payloads[0].chunk_id.startswith("M007-2014-01-14T10:00:00Z-")


def test_rebuilding_is_deterministic_and_leaves_the_input_frame_unchanged():
    """CONT-03: same chunk, same chunk_id and body; the builder is pure."""
    records = [
        make_record("2014-01-14T10:00:00", rpm=None),
        make_record("2014-01-14T11:00:00"),
    ]
    imputed = process_chunk(SensorBatch.model_validate({"records": records})).imputed
    before = imputed.clone()

    first = build_c2_requests(imputed)
    second = build_c2_requests(imputed)

    assert [p.chunk_id for p in first] == [p.chunk_id for p in second]
    assert [p.body for p in first] == [p.body for p in second]
    assert imputed.equals(before)


def test_chunks_with_different_content_get_different_chunk_ids():
    """WR-02: same machine and first timestamp but a different body is a new id."""
    short = build([make_record("2014-01-14T10:00:00")])[0]
    longer = build(
        [make_record("2014-01-14T10:00:00"), make_record("2014-01-14T11:00:00")]
    )[0]
    corrected = build([make_record("2014-01-14T10:00:00", temperature=71.0)])[0]

    assert short.body != longer.body
    assert len({short.chunk_id, longer.chunk_id, corrected.chunk_id}) == 3


def test_identical_content_gives_the_same_chunk_id():
    """WR-02: a retry or resend of the same content keeps its id."""
    records = [make_record("2014-01-14T10:00:00"), make_record("2014-01-14T11:00:00")]

    assert build(records)[0].chunk_id == build(list(reversed(records)))[0].chunk_id


def test_every_chunk_id_matches_the_header_safe_pattern():
    """CONT-03, T-01-06: chunk_id holds only M, digits, '-', ':', '.', 'T', 'Z', a-f."""
    pattern = re.compile(
        r"^M0(0[1-9]|1[0-9]|20)-\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z"
        r"-[0-9a-f]{12}$"
    )
    payloads = build(
        [
            make_record("2014-01-14T10:00:00.25Z", machine_id="M001"),
            make_record("2014-01-14T10:00:00", machine_id="M020"),
            make_record("2014-01-14", machine_id="M013"),
        ]
    )

    assert len(payloads) == 3
    assert all(pattern.match(p.chunk_id) for p in payloads)


def test_machine_level_null_is_sent_as_null_with_missing_value_on_every_reading():
    """CONT-06: a sensor with no reading for the machine cannot be imputed."""
    payloads = build(
        [
            make_record("2014-01-14T10:00:00", temperature=None),
            make_record("2014-01-14T11:00:00", temperature=None),
        ]
    )

    readings = payloads[0].body["sensor_readings"]
    assert [r["temperature"] for r in readings] == [None, None]
    assert [r["flags"] for r in readings] == [{"temperature": ["missing_value"]}] * 2


def test_nan_rpm_is_sent_as_null_with_missing_value():
    """CONT-06: NaN cannot arrive via the API but is still treated as missing."""
    payloads = build_c2_requests(
        frame([direct_row("2014-01-14T10:00:00", rpm=float("nan"))])
    )

    reading = payloads[0].body["sensor_readings"][0]
    assert reading["rpm"] is None
    assert reading["flags"] == {"rpm": ["missing_value"]}


def test_reading_with_all_five_sensors_missing_has_five_nulls_and_five_flags():
    """CONT-05: an all-null reading is sent and still validates."""
    sensors = dict.fromkeys(SENSOR_DATA)
    payloads = build([make_record("2014-01-14T10:00:00", **sensors)])

    reading = payloads[0].body["sensor_readings"][0]
    assert [reading[sensor] for sensor in SENSOR_DATA] == [None] * 5
    assert reading["flags"] == {sensor: ["missing_value"] for sensor in SENSOR_DATA}
    assert C2Request.model_validate(payloads[0].body) == payloads[0].request


def test_imputed_value_equal_to_an_observed_value_is_still_flagged():
    """CONT-05: flags come from the *_imputed column, never from comparing values."""
    payloads = build(
        [
            make_record("2014-01-14T09:00:00"),
            make_record("2014-01-14T10:00:00", temperature=None),
            make_record("2014-01-14T11:00:00"),
        ]
    )

    readings = payloads[0].body["sensor_readings"]
    assert [r["temperature"] for r in readings] == [70.0, 70.0, 70.0]
    assert [r["flags"] for r in readings] == [
        {},
        {"temperature": ["missing_value"]},
        {},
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

    assert imputed[0].body["sensor_readings"][1]["rpm"] == 1500.5
    rpm = from_int[0].body["sensor_readings"][0]["rpm"]
    assert rpm == 1500.0
    assert isinstance(rpm, float)


def test_overload_operating_mode_passes_through_unchanged():
    """D-06: OVERLOAD is sent as-is."""
    payloads = build([make_record("2014-01-14T10:00:00", mode="OVERLOAD")])

    assert payloads[0].body["sensor_readings"][0]["operating_mode"] == "OVERLOAD"


def test_anomaly_and_imputed_columns_never_leak_into_readings():
    """CONT-05, M6: only the eight contract keys appear, in the contract order."""
    extras = {
        "anomaly": pl.Int64,
        "anomaly_type": pl.String,
        "concept_drift_active": pl.Boolean,
    }
    row = direct_row("2014-01-14T10:00:00")
    row.update(anomaly=1, anomaly_type="spike", concept_drift_active=True)
    payloads = build_c2_requests(frame([row], extra_columns=extras))

    reading = payloads[0].body["sensor_readings"][0]
    assert list(reading) == READING_KEYS


def test_flag_keys_follow_sensor_order_with_one_missing_value_each():
    """CONT-05, D-03: power and temperature flagged -> temperature key first."""
    payloads = build_c2_requests(
        frame(
            [
                direct_row(
                    "2014-01-14T10:00:00",
                    power_imputed=True,
                    temperature_imputed=True,
                )
            ]
        )
    )

    flags = payloads[0].body["sensor_readings"][0]["flags"]
    assert list(flags) == ["temperature", "power"]
    assert flags == {"temperature": ["missing_value"], "power": ["missing_value"]}


def test_only_the_missing_value_flag_is_ever_emitted():
    """CONT-07: value_spike and sensor_drift are never produced."""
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

    emitted = {
        name
        for payload in [*mixed, *nan]
        for reading in payload.body["sensor_readings"]
        for names in reading["flags"].values()
        for name in names
    }
    assert emitted == {"missing_value"}


@pytest.mark.parametrize("sensor", SENSOR_DATA)
def test_frame_without_an_imputed_flag_column_is_rejected(sensor):
    """CONT-05: a missing <sensor>_imputed column fails loudly, never unflagged."""
    imputed = frame([direct_row("2014-01-14T10:00:00")]).drop(f"{sensor}_imputed")

    with pytest.raises(ValueError, match=f"{sensor}_imputed"):
        build_c2_requests(imputed)
