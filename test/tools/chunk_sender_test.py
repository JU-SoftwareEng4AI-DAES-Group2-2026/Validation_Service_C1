"""Unit tests for tools/chunk_sender.py, using a small synthetic dataset in in-memory SQLite."""

import importlib.util
import json
import sys
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import polars as pl
import pytest

from validation_service_c1.db.database_schema import SensorReading

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "chunk_sender.py"

spec = importlib.util.spec_from_file_location("chunk_sender", SCRIPT)

if spec is None or spec.loader is None:
    raise ImportError(f"Could not load module from {SCRIPT}")

chunk_sender = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chunk_sender)

DATASET_START = datetime(2012, 1, 14)
YEAR3_START = datetime(2014, 1, 14)
YEAR3_END = datetime(2015, 1, 14)
MACHINES = ["M001", "M002"]


@pytest.fixture
def dataset(sqlite_engine, db_session, monkeypatch):
    """Seed sensor_readings in in-memory SQLite and point the sender at it.

    Year 1, year 2 and the first day after year 3 are seeded too, so the
    year-3 filter in load_year3 is really exercised.

    Returns:
        The seeded year 3 readings as a Polars DataFrame.
    """
    year3 = (
        make_day(YEAR3_START)
        + make_day(YEAR3_START + timedelta(days=1), temperature=None)
        + make_day(YEAR3_END - timedelta(days=1))
    )
    other_years = make_day(DATASET_START) + make_day(datetime(2013, 6, 1)) + make_day(YEAR3_END)
    db_session.add_all(SensorReading(**row) for row in year3 + other_years)
    db_session.commit()

    monkeypatch.setattr(chunk_sender, "engine", sqlite_engine)
    return pl.DataFrame(year3).sort("timestamp", "machine_id")


def make_day(day: datetime, temperature: float | None = 50.0) -> list[dict]:
    """24 hourly rows per machine for one day, with the label columns the sender must drop."""
    return [
        {
            "timestamp": day + timedelta(hours=h),
            "machine_id": m,
            "operating_mode": "NORMAL",
            "temperature": temperature,
            "vibration": 2.0,
            "pressure": 98.0,
            "rpm": 1500.0,
            "power": 210.0,
            "anomaly": False,
            "anomaly_type": None,
            "failure_probability_gt": 0.01,
            "failure_in_7_days": False,
            "remaining_useful_life_hours": 1000,
            "failure_type": "none",
            "important_features": "temperature",
            "maintenance_action": "none",
            "priority": "low",
            "concept_drift_active": True,
        }
        for m in MACHINES
        for h in range(24)
    ]


def run_main(monkeypatch, *args: str) -> list[float]:
    """Run main() with CLI args; return the sleep durations instead of actually sleeping."""
    sleeps: list[float] = []
    monkeypatch.setattr(sys, "argv", ["chunk_sender.py", *args])
    monkeypatch.setattr(chunk_sender.time, "sleep", sleeps.append)
    chunk_sender.main()
    return sleeps


# --- load_year3 -------------------------------------------------------------


def test_load_year3_keeps_only_year_3(dataset):
    days = chunk_sender.load_year3()["timestamp"].dt.date().unique().sort().to_list()
    assert [str(d) for d in days] == ["2014-01-14", "2014-01-15", "2015-01-13"]


def test_load_year3_keeps_only_sensor_columns(dataset):
    df = chunk_sender.load_year3()
    assert df.columns == chunk_sender.COLUMNS
    assert df.schema["machine_id"] == pl.String
    assert df.schema["operating_mode"] == pl.String
    assert df.schema["timestamp"] == pl.Datetime("us")


def test_load_year3_on_an_empty_table_returns_no_rows(sqlite_engine, monkeypatch):
    monkeypatch.setattr(chunk_sender, "engine", sqlite_engine)
    df = chunk_sender.load_year3()
    assert df.height == 0
    assert df.columns == chunk_sender.COLUMNS


@pytest.mark.parametrize(
    ("ts", "years", "expected"),
    [
        (datetime(2012, 1, 14, 5), 2, datetime(2014, 1, 14, 5)),
        (datetime(2012, 2, 29), 1, datetime(2013, 2, 28)),  # same as PostgreSQL INTERVAL
        (datetime(2012, 2, 29), 4, datetime(2016, 2, 29)),
    ],
)
def test_add_years(ts, years, expected):
    assert chunk_sender.add_years(ts, years) == expected


# --- select -------------------------------------------------------------------


def test_select_filters_machines(dataset):
    df = chunk_sender.select(chunk_sender.load_year3(), machines=["M002"])
    assert df["machine_id"].unique().to_list() == ["M002"]


def test_select_rejects_unknown_machine(dataset):
    with pytest.raises(ValueError, match="M999"):
        chunk_sender.select(chunk_sender.load_year3(), machines=["M001", "M999"])


def test_select_date_range_is_inclusive(dataset):
    df = chunk_sender.select(chunk_sender.load_year3(), start=date(2014, 1, 15), end=date(2015, 1, 13))
    days = df["timestamp"].dt.date().unique().sort().to_list()
    assert days == [date(2014, 1, 15), date(2015, 1, 13)]


def test_select_days_counts_from_start(dataset):
    df = chunk_sender.select(chunk_sender.load_year3(), start=date(2014, 1, 15), days=1)
    assert df["timestamp"].dt.date().unique().to_list() == [date(2014, 1, 15)]


# --- make_chunks --------------------------------------------------------------


def test_make_chunks_default_is_one_machine_day(dataset):
    windows = chunk_sender.make_chunks(chunk_sender.load_year3())
    assert len(windows) == 3
    assert all(len(w) == len(MACHINES) and all(len(c) == 24 for c in w) for w in windows)


def test_make_chunks_respects_chunk_hours(dataset):
    df = chunk_sender.select(chunk_sender.load_year3(), days=1)
    windows = chunk_sender.make_chunks(df, chunk_hours=6)
    assert len(windows) == 4
    assert [c["timestamp"] for c in windows[1][0]] == [f"2014-01-14T{h:02d}:00:00" for h in range(6, 12)]


def test_make_chunks_formats_values_for_json(dataset):
    first = chunk_sender.make_chunks(chunk_sender.load_year3())[0][0][0]
    assert first["timestamp"] == "2014-01-14T00:00:00"
    assert first["machine_id"] == "M001"
    assert list(first) == chunk_sender.COLUMNS


def test_make_chunks_is_deterministic(dataset):
    df = chunk_sender.load_year3()
    assert chunk_sender.make_chunks(df, 5) == chunk_sender.make_chunks(df.reverse(), 5)


def test_make_chunks_rejects_zero_hours(dataset):
    with pytest.raises(ValueError):
        chunk_sender.make_chunks(chunk_sender.load_year3(), chunk_hours=0)


# --- main, dry run ----------------------------------------------------------


def test_dry_run_sends_one_chunk_per_machine_per_day(dataset, monkeypatch, capsys):
    run_main(monkeypatch, "--dry-run")
    chunks = [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    assert len(chunks) == 3 * len(MACHINES)
    for chunk in chunks:
        records = chunk["records"]
        assert len(records) == 24
        assert {r["machine_id"] for r in records} == {records[0]["machine_id"]}
        assert {r["timestamp"][:10] for r in records} == {records[0]["timestamp"][:10]}
        assert list(records[0]) == chunk_sender.COLUMNS
        assert [r["timestamp"] for r in records] == sorted(r["timestamp"] for r in records)


def test_missing_temperature_is_sent_as_null(dataset, monkeypatch, capsys):
    run_main(monkeypatch, "--dry-run")
    out = capsys.readouterr().out.splitlines()
    day2 = [json.loads(line) for line in out if '"2014-01-15T' in line]
    assert day2 and all(r["temperature"] is None for c in day2 for r in c["records"])


def test_days_limits_output_and_dry_run_does_not_sleep(dataset, monkeypatch, capsys):
    sleeps = run_main(monkeypatch, "--dry-run", "--days", "2", "--interval", "1.5")
    assert len(capsys.readouterr().out.splitlines()) == 2 * len(MACHINES)
    assert sleeps == []


def test_cli_options_combine(dataset, monkeypatch, capsys):
    run_main(
        monkeypatch,
        "--dry-run",
        "--machines",
        "M002",
        "--start",
        "2014-01-15",
        "--end",
        "2014-01-15",
        "--chunk-hours",
        "12",
    )
    chunks = [json.loads(line)["records"] for line in capsys.readouterr().out.splitlines()]
    assert [len(c) for c in chunks] == [12, 12]
    assert {r["machine_id"] for c in chunks for r in c} == {"M002"}


def test_cli_errors_when_nothing_matches(dataset, monkeypatch):
    with pytest.raises(SystemExit):
        run_main(monkeypatch, "--dry-run", "--start", "2020-01-01")


# --- post_chunk ---------------------------------------------------------------


@pytest.fixture
def server():
    """A local HTTP server that records POST bodies and answers with a configurable status."""
    received: list[dict] = []
    state = {"status": 202}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers["Content-Length"])
            received.append({"path": self.path, "body": json.loads(self.rfile.read(length))})
            self.send_response(state["status"])
            self.end_headers()

        def log_message(self, format: str, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1/chunks", received, state
    httpd.shutdown()


def test_post_chunk_sends_records_and_returns_status(server):
    url, received, _ = server
    records = [{"machine_id": "M001", "temperature": None}]

    assert chunk_sender.post_chunk(url, records) == "202"
    assert received == [{"path": "/v1/chunks", "body": {"records": records}}]


def test_post_chunk_reports_http_errors(server):
    url, _, state = server
    state["status"] = 422
    assert chunk_sender.post_chunk(url, [{}]) == "HTTP 422"


def test_post_chunk_reports_unreachable_server_without_raising():
    status = chunk_sender.post_chunk("http://127.0.0.1:9/v1/chunks", [{}])
    assert status.startswith("failed (")


def test_main_posts_every_chunk(dataset, server, monkeypatch, capsys):
    url, received, _ = server
    sleeps = run_main(monkeypatch, "--url", url, "--interval", "1.5")

    assert len(received) == 3 * len(MACHINES)
    assert sleeps == [1.5, 1.5]  # between the 3 windows, none after the last
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "2014-01-14T00:00:00 M001: 24 records -> 202"
