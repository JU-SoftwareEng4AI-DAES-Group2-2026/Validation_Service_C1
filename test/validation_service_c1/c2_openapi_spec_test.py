"""Tests for docs/c2-openapi.yaml and the models generated from it.

Covers CONT2-01 (the spec) and CONT2-02 (generated models, staleness check).
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from validation_service_c1.c2_client.models import MachineDataRequest, Reading

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "docs" / "c2-openapi.yaml"
MODELS_RELPATH = Path("src/validation_service_c1/c2_client/models.py")

# C2's example body of 2026-12-01, copied verbatim from 01.1-CONTEXT.md.
C2_EXAMPLE: dict[str, Any] = {
    "schema_version": "1.0",
    "chunk_id": "M006-2013-09-02T14:00:00Z",
    "machine_id": "M006",
    "model_version": "c1-unusual-condition",
    "data_drift": {
        "detected": True,
        "sensors": ["rpm", "temperature"],
        "since": "2013-07-15T00:00:00Z",
    },
    "readings": [
        {
            "timestamp": "2013-09-02T14:00:00Z",
            "operating_mode": "NORMAL",
            "temperature": 55.8,
            "vibration": 4.71,
            "pressure": 96.4,
            "rpm": 1652.3,
            "power": 224.1,
            "unusual_operating_condition": None,
            "quality_flags": [
                {
                    "sensor": "temperature",
                    "issue": "missing_value",
                    "action": "imputed",
                    "original_value": None,
                }
            ],
        }
    ],
}


def _run_check(cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run the generator's --check from ``cwd``.

    sys.executable, not a bare executable name: the Docker test stage has no
    .venv/bin on PATH.
    """
    return subprocess.run(
        [sys.executable, "-m", "datamodel_code_generator", "--check"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_c2_example_round_trips_through_the_generated_request_model():
    """C2's example validates and dumps back key for key, in the same order."""
    request = MachineDataRequest.model_validate(C2_EXAMPLE)

    assert json.dumps(request.model_dump(mode="json")) == json.dumps(C2_EXAMPLE)


def test_generated_reading_rejects_nan():
    """The strict base class is wired in: NaN is not a valid temperature."""
    reading = {**C2_EXAMPLE["readings"][0], "temperature": float("nan")}

    with pytest.raises(ValidationError):
        Reading.model_validate(reading)


def test_generated_models_are_current():
    """models.py is exactly what datamodel-codegen makes from the spec."""
    result = _run_check(REPO_ROOT)

    assert result.returncode == 0, result.stdout + result.stderr


def test_check_reports_stale_models(tmp_path):
    """A changed models.py makes --check exit 1."""
    for relpath in (
        Path("pyproject.toml"),
        Path("docs/c2-openapi.yaml"),
        MODELS_RELPATH,
    ):
        target = tmp_path / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / relpath, target)
    with (tmp_path / MODELS_RELPATH).open("a", encoding="utf-8") as stale:
        stale.write("# stale\n")

    result = _run_check(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
