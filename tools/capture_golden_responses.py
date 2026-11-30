"""Capture the pre-refactor POST /v1/chunks responses once, as a golden fixture.

The fixture must predate the service extraction (REF-01): it records the exact
status code and raw body text of every case, and the golden test replays them byte
for byte afterwards. It refuses to overwrite an existing fixture unless --force is
given, so a later refactor cannot silently absorb a changed response.

    uv run python tools/capture_golden_responses.py
    uv run python tools/capture_golden_responses.py --output some/other/path.json
"""

import argparse
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from validation_service_c1.receive_chunks import app

DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent.parent
    / "test"
    / "validation_service_c1"
    / "golden"
    / "chunk_responses.json"
)


def rec(timestamp, machine_id="M001", mode="NORMAL", **overrides):
    """Build one raw reading; the timestamp is used verbatim."""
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


# Every machine id is inside M001-M020 and no case repeats one machine at one UTC
# instant: those responses change on purpose under REF-02 and D-10.
CASES = {
    "naive": [
        rec("2014-01-14T10:00:00"),
        rec("2014-01-14T11:00:00", temperature=None),
    ],
    "z": [
        rec("2014-01-14T10:00:00Z"),
        rec("2014-01-14T11:00:00Z", rpm=None),
    ],
    "plus02": [
        rec("2014-01-14T12:00:00+02:00"),
        rec("2014-01-14T13:00:00+02:00", power=None),
    ],
    "minus05": [rec("2014-01-14T05:00:00-05:00")],
    "micro": [
        rec("2014-01-14T10:00:00.123456"),
        rec("2014-01-14T10:00:01.5Z"),
    ],
    "dateonly": [rec("2014-01-14")],
    "space_sep": [rec("2014-01-14 10:00:00")],
    "mixed_spellings_diff_times": [
        rec("2014-01-14T10:00:00"),
        rec("2014-01-14T13:00:00+02:00"),
        rec("2014-01-14T12:00:00Z"),
    ],
    "unsorted_multi": [
        rec("2014-01-14T11:00:00", "M002", mode="idle"),
        rec("2014-01-14T10:00:00", "M001"),
        rec("2014-01-14T09:00:00", "M002", temperature=None),
    ],
    "whole_null": [
        rec("2014-01-14T10:00:00", temperature=None),
        rec("2014-01-14T11:00:00", temperature=None),
    ],
    "int_values": [rec("2014-01-14T10:00:00", rpm=1500, temperature=70)],
    "bad_mode": [rec("2014-01-14T10:00:00", mode="banana")],  # 422
    "bad_ts": [rec("nope")],  # 422
    "empty": [],  # 422
    "same_ts_two_machines": [
        rec("2014-01-14T10:00:00", "M001"),
        rec("2014-01-14T10:00:00", "M002", temperature=None),
        rec("2014-01-14T11:00:00", "M002"),
    ],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite an existing fixture"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"fixture path (default {DEFAULT_OUTPUT})",
    )
    args = parser.parse_args(argv)

    if args.output.exists() and not args.force:
        print(
            f"{args.output} already exists; refusing to overwrite without --force",
            file=sys.stderr,
        )
        return 1

    client = TestClient(app)
    captured = {}
    for name, records in CASES.items():
        response = client.post("/v1/chunks", json={"records": records})
        captured[name] = {
            "records": records,
            "status": response.status_code,
            "body": response.content.decode(),
        }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(captured, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
