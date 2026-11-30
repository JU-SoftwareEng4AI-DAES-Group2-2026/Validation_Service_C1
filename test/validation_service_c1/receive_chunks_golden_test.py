"""REF-01 byte-identity guard for POST /v1/chunks.

The fixture golden/chunk_responses.json was captured once from the pre-refactor
tree by tools/capture_golden_responses.py. Never regenerate it to absorb a change:
a diverging case is a regression to fix in the code.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from validation_service_c1.receive_chunks import app

FIXTURE = Path(__file__).resolve().parent / "golden" / "chunk_responses.json"
GOLDEN = json.loads(FIXTURE.read_text(encoding="utf-8"))

EXPECTED_CASES = [
    "naive",
    "z",
    "plus02",
    "minus05",
    "micro",
    "dateonly",
    "space_sep",
    "mixed_spellings_diff_times",
    "unsorted_multi",
    "whole_null",
    "int_values",
    "bad_mode",
    "bad_ts",
    "empty",
    "same_ts_two_machines",
]

client = TestClient(app)


def test_fixture_has_all_cases():
    """The fixture holds every expected case, so an empty file cannot pass vacuously."""
    assert list(GOLDEN) == EXPECTED_CASES


@pytest.mark.parametrize("name", EXPECTED_CASES, ids=EXPECTED_CASES)
def test_response_is_byte_identical(name):
    """Status code and raw body text match the pre-refactor capture exactly."""
    case = GOLDEN[name]
    response = client.post("/v1/chunks", json={"records": case["records"]})
    assert response.status_code == case["status"]
    assert response.content.decode() == case["body"]
