"""Tests for docs/c2-openapi.yaml and the models generated from it.

Covers CONT2-01 (the spec), CONT2-02 (generated models, staleness check) and
CONT2-03 (the spec and the models give the same verdicts).
"""

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, get_args

import jsonschema
import openapi_spec_validator
import pytest
import yaml
from pydantic import ValidationError

from validation_service_c1.c2_client import models
from validation_service_c1.c2_client.models import MachineDataRequest, Reading
from validation_service_c1.c2_contract import UTC_TIMESTAMP_PATTERN
from validation_service_c1.detect_and_impute import SensorName
from validation_service_c1.schema import MACHINE_ID_PATTERN, OperatingMode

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


# Spec


def load_spec() -> dict[str, Any]:
    """Load the spec with safe_load only (never an unsafe YAML loader)."""
    with SPEC_PATH.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


SPEC = load_spec()
SCHEMAS = SPEC["components"]["schemas"]
SENSORS = list(get_args(SensorName))
CHUNK_ID_PATTERN = MACHINE_ID_PATTERN[:-1] + "-" + UTC_TIMESTAMP_PATTERN[1:]


def test_spec_is_valid_openapi_3_1():
    """The spec passes the OpenAPI validator and declares version 3.1.0."""
    openapi_spec_validator.validate(load_spec())

    assert SPEC["openapi"] == "3.1.0"


def test_spec_describes_only_post_api_v1_data():
    """One path, one method, the five documented responses, X-Chunk-Id optional."""
    assert list(SPEC["paths"]) == ["/api/v1/data"]
    operation = SPEC["paths"]["/api/v1/data"]
    assert list(operation) == ["post"]
    assert set(operation["post"]["responses"]) == {"200", "400", "422", "500", "503"}
    (header,) = operation["post"]["parameters"]
    assert header["name"] == "X-Chunk-Id"
    assert header["in"] == "header"
    assert header["required"] is False


def test_spec_vocabularies_equal_the_ingest_definitions():
    """Sensor names and operating modes are defined once, in the ingest code."""
    reading = SCHEMAS["Reading"]["properties"]
    assert [name for name in reading if name in SENSORS] == SENSORS
    assert SCHEMAS["QualityFlag"]["properties"]["sensor"]["enum"] == SENSORS
    assert SCHEMAS["DataDrift"]["properties"]["sensors"]["items"]["enum"] == SENSORS
    assert reading["operating_mode"]["enum"] == list(get_args(OperatingMode))


def test_spec_patterns_equal_the_code_definitions():
    """Machine id, timestamp and chunk_id patterns come from the code constants."""
    request = SCHEMAS["MachineDataRequest"]["properties"]
    header = SPEC["paths"]["/api/v1/data"]["post"]["parameters"][0]["schema"]
    assert request["machine_id"]["pattern"] == MACHINE_ID_PATTERN
    assert request["chunk_id"]["pattern"] == CHUNK_ID_PATTERN
    assert header["pattern"] == CHUNK_ID_PATTERN
    assert SCHEMAS["Reading"]["properties"]["timestamp"]["pattern"] == (
        UTC_TIMESTAMP_PATTERN
    )
    assert SCHEMAS["DataDrift"]["properties"]["since"]["pattern"] == (
        UTC_TIMESTAMP_PATTERN
    )


def test_spec_closed_vocabularies_and_versions():
    """issue, action and schema_version are the closed sets the builder emits."""
    flag = SCHEMAS["QualityFlag"]["properties"]
    assert flag["issue"]["enum"] == ["missing_value"]
    assert flag["action"]["enum"] == ["imputed", "left_missing"]
    assert SCHEMAS["MachineDataRequest"]["properties"]["schema_version"]["enum"] == [
        "1.0"
    ]


def _keys(node: Any) -> list[str]:
    """Collect every mapping key in a loaded YAML tree."""
    if isinstance(node, dict):
        return [*node, *(key for value in node.values() for key in _keys(value))]
    if isinstance(node, list):
        return [key for value in node for key in _keys(value)]
    return []


def test_spec_has_no_generator_code_hooks():
    """No x-python-* key can steer the generator into emitting custom code."""
    assert [key for key in _keys(SPEC) if str(key).startswith("x-python")] == []


# Spec and models agree


def clean_reading(**overrides: Any) -> dict[str, Any]:
    """Build a valid clean reading, with ``overrides`` applied."""
    return {
        "timestamp": "2014-01-14T10:00:00Z",
        "operating_mode": "NORMAL",
        "temperature": 55.8,
        "vibration": 4.71,
        "pressure": 96.4,
        "rpm": 1652.3,
        "power": 224.1,
        "unusual_operating_condition": False,
        "quality_flags": [],
        **overrides,
    }


def flag(sensor: str = "temperature", action: str = "imputed", **overrides: Any):
    """Build a missing_value flag, with ``overrides`` applied."""
    return {
        "sensor": sensor,
        "issue": "missing_value",
        "action": action,
        "original_value": None,
        **overrides,
    }


def without(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Return a copy of ``payload`` with ``key`` removed."""
    return {name: value for name, value in payload.items() if name != key}


def drift(**overrides: Any) -> dict[str, Any]:
    """Build a valid data_drift with nothing detected."""
    return {"detected": False, "sensors": [], "since": None, **overrides}


def _request(**overrides: Any) -> dict[str, Any]:
    """Build a valid one-reading request, with ``overrides`` applied."""
    return {
        **C2_EXAMPLE,
        "data_drift": drift(),
        "readings": [clean_reading()],
        "chunk_id": "M006-2014-01-14T10:00:00Z",
        **overrides,
    }


SINCE = "2013-07-15T00:00:00Z"
ALL_NULL = {sensor: None for sensor in SENSORS}
ALL_LEFT_MISSING = [flag(sensor, "left_missing") for sensor in SENSORS]

# (component, instance, expected_valid): every clause of the spec, both ways.
AGREEMENT_CASES = [
    ("Reading", clean_reading(), True),
    ("Reading", clean_reading(rpm=1500), True),
    (
        "Reading",
        clean_reading(
            temperature=None,
            unusual_operating_condition=None,
            quality_flags=[flag(action="left_missing")],
        ),
        True,
    ),
    (
        "Reading",
        clean_reading(unusual_operating_condition=None, quality_flags=[flag()]),
        True,
    ),
    (
        "Reading",
        clean_reading(
            **ALL_NULL,
            unusual_operating_condition=None,
            quality_flags=ALL_LEFT_MISSING,
        ),
        True,
    ),
    ("Reading", clean_reading(temperature=None), False),
    (
        "Reading",
        clean_reading(
            temperature=None, unusual_operating_condition=None, quality_flags=[flag()]
        ),
        False,
    ),
    (
        "Reading",
        clean_reading(
            temperature=None,
            unusual_operating_condition=None,
            quality_flags=[flag("rpm", "left_missing")],
        ),
        False,
    ),
    (
        "Reading",
        clean_reading(
            unusual_operating_condition=None,
            quality_flags=[flag("rpm", "left_missing")],
        ),
        False,
    ),
    (
        "Reading",
        clean_reading(
            rpm=None,
            unusual_operating_condition=None,
            quality_flags=[flag("rpm", "left_missing"), flag("rpm", "imputed")],
        ),
        False,
    ),
    (
        "Reading",
        clean_reading(
            unusual_operating_condition=None,
            quality_flags=[flag(), flag(action="left_missing")],
        ),
        False,
    ),
    ("Reading", clean_reading(unusual_operating_condition=None), False),
    (
        "Reading",
        clean_reading(unusual_operating_condition=True, quality_flags=[flag()]),
        False,
    ),
    (
        "Reading",
        clean_reading(unusual_operating_condition=False, quality_flags=[flag()]),
        False,
    ),
    (
        "Reading",
        clean_reading(
            unusual_operating_condition=None,
            quality_flags=[flag(original_value=12.5)],
        ),
        False,
    ),
    ("Reading", clean_reading(temperature="55.8"), False),
    ("Reading", clean_reading(operating_mode="normal"), False),
    ("Reading", clean_reading(timestamp="2014-01-14 10:00:00"), False),
    ("Reading", clean_reading(surprise=1), False),
    ("Reading", without(clean_reading(), "rpm"), False),
    ("QualityFlag", flag(), True),
    ("QualityFlag", flag(action="left_missing"), True),
    ("QualityFlag", flag(original_value=12.5), False),
    ("QualityFlag", flag(issue="value_spike"), False),
    ("QualityFlag", flag(action="dropped"), False),
    ("QualityFlag", flag(sensor="humidity"), False),
    ("QualityFlag", flag(surprise=1), False),
    ("DataDrift", drift(), True),
    ("DataDrift", drift(detected=True, sensors=["rpm"], since=SINCE), True),
    ("DataDrift", drift(sensors=["rpm"]), False),
    ("DataDrift", drift(detected=True, since=SINCE), False),
    ("DataDrift", drift(detected=True, sensors=["rpm"]), False),
    (
        "DataDrift",
        drift(detected=True, sensors=["rpm", "rpm"], since=SINCE),
        False,
    ),
    ("DataDrift", drift(detected=True, sensors=["humidity"], since=SINCE), False),
    ("DataDrift", drift(detected=True, sensors=["rpm"], since="2013-07-15"), False),
    ("DataDrift", without(drift(), "since"), False),
    ("MachineDataRequest", C2_EXAMPLE, True),
    ("MachineDataRequest", _request(), True),
    # The machine_id range M001..M020 is carried by the spec pattern.
    (
        "MachineDataRequest",
        _request(machine_id="M001", chunk_id="M001-2014-01-14T10:00:00Z"),
        True,
    ),
    (
        "MachineDataRequest",
        _request(machine_id="M020", chunk_id="M020-2014-01-14T10:00:00Z"),
        True,
    ),
    (
        "MachineDataRequest",
        _request(machine_id="M000", chunk_id="M000-2014-01-14T10:00:00Z"),
        False,
    ),
    (
        "MachineDataRequest",
        _request(machine_id="M021", chunk_id="M021-2014-01-14T10:00:00Z"),
        False,
    ),
    (
        "MachineDataRequest",
        _request(machine_id="m006", chunk_id="m006-2014-01-14T10:00:00Z"),
        False,
    ),
    # A chunk_id that breaks the pattern: no timestamp, bad shape, lower case.
    ("MachineDataRequest", _request(chunk_id="M006"), False),
    ("MachineDataRequest", _request(chunk_id="M006-2014-01-14T10:00:00"), False),
    ("MachineDataRequest", _request(chunk_id="m006-2014-01-14T10:00:00Z"), False),
    ("MachineDataRequest", _request(schema_version="1.1"), False),
    ("MachineDataRequest", _request(model_version=""), False),
    ("MachineDataRequest", _request(readings=[]), False),
    ("MachineDataRequest", {**_request(), "surprise": 1}, False),
    ("MachineDataRequest", without(_request(), "data_drift"), False),
    ("MachineDataRequest", without(_request(), "model_version"), False),
    ("MachineDataRequest", without(_request(), "readings"), False),
]


def jsonschema_accepts(component: str, instance: Any) -> bool:
    """Check ``instance`` against one spec component with plain JSON Schema."""
    validator = jsonschema.Draft202012Validator(
        {
            "$ref": f"#/components/schemas/{component}",
            "components": SPEC["components"],
        }
    )
    return validator.is_valid(instance)


def model_accepts(component: str, instance: Any) -> bool:
    """Check ``instance`` against the generated model of the same name."""
    try:
        getattr(models, component).model_validate(copy.deepcopy(instance))
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    ("component", "instance", "expected_valid"),
    AGREEMENT_CASES,
    ids=[f"{case[0]}-{index}" for index, case in enumerate(AGREEMENT_CASES)],
)
def test_spec_and_generated_model_give_the_same_verdict(
    component, instance, expected_valid
):
    """Rules stated in the spec and in the models cannot drift apart."""
    assert jsonschema_accepts(component, instance) is expected_valid
    assert model_accepts(component, instance) is expected_valid


# Rules only the models enforce. The spec checks shape; these need a number's
# finiteness, a calendar, or a comparison across fields. If one moves into the
# spec, the matching row here fails and has to be moved to AGREEMENT_CASES.
MODEL_ONLY_RULES = [
    ("Reading", clean_reading(temperature=float("nan")), "NaN"),
    ("Reading", clean_reading(temperature=float("inf")), "inf"),
    (
        "Reading",
        clean_reading(timestamp="2014-13-01T00:00:00Z"),
        "month 13 timestamp",
    ),
    (
        "DataDrift",
        drift(detected=True, sensors=["rpm"], since="2013-13-15T00:00:00Z"),
        "calendar-invalid since",
    ),
    (
        "MachineDataRequest",
        _request(
            readings=[
                clean_reading(timestamp="2014-01-14T11:00:00Z"),
                clean_reading(),
            ],
            chunk_id="M006-2014-01-14T11:00:00Z",
        ),
        "unsorted readings",
    ),
    (
        "MachineDataRequest",
        _request(readings=[clean_reading(), clean_reading()]),
        "duplicate reading timestamps",
    ),
    (
        "MachineDataRequest",
        _request(chunk_id="M006-2014-01-14T11:00:00Z"),
        "chunk_id not matching the first reading",
    ),
    (
        "MachineDataRequest",
        _request(chunk_id="M007-2014-01-14T10:00:00Z"),
        "chunk_id naming another machine",
    ),
]


@pytest.mark.parametrize(
    ("component", "instance"),
    [case[:2] for case in MODEL_ONLY_RULES],
    ids=[case[2] for case in MODEL_ONLY_RULES],
)
def test_model_only_rules_are_rejected_by_models_and_not_by_the_spec(
    component, instance
):
    """Each rule is enforced by the model alone; the spec accepts the instance."""
    assert jsonschema_accepts(component, instance) is True
    assert model_accepts(component, instance) is False
