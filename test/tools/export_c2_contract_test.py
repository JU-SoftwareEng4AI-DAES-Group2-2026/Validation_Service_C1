"""Tests for tools/export_c2_contract.py and the example block of the contract doc."""

import importlib.util
import json
import os
import re
import shutil
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

from validation_service_c1.c2_client.models import MachineDataRequest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "tools" / "export_c2_contract.py"

spec = importlib.util.spec_from_file_location("export_c2_contract", SCRIPT)

if spec is None or spec.loader is None:
    raise ImportError(f"Could not load module from {SCRIPT}")

export_c2_contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export_c2_contract)

EXAMPLES_SCRIPT = REPO_ROOT / "tools" / "c2_examples.py"

examples_spec = importlib.util.spec_from_file_location("c2_examples", EXAMPLES_SCRIPT)

if examples_spec is None or examples_spec.loader is None:
    raise ImportError(f"Could not load module from {EXAMPLES_SCRIPT}")

c2_examples = importlib.util.module_from_spec(examples_spec)
examples_spec.loader.exec_module(c2_examples)

SPEC_PATH = REPO_ROOT / "docs" / "c2-openapi.yaml"

DOC_RELPATH = export_c2_contract.DOC_RELPATH
EXAMPLES_START = export_c2_contract.EXAMPLES_START
EXAMPLES_END = export_c2_contract.EXAMPLES_END

HEADINGS = [
    "# C1 -> C2 request contract v2 (C1 side of C2's revised format)",
    "## Approval status",
    "## Endpoint and headers",
    "## OpenAPI spec and generated models",
    "## Request body",
    "## Readings",
    "## Quality flags",
    "## Placeholders until detectors exist",
    "## Imputation",
    "## Delivery semantics",
    "## Questions for C2",
    "## Examples",
]


def make_root(tmp_path: Path) -> Path:
    """Build a temporary repo root holding a copy of the committed doc."""
    (tmp_path / "docs").mkdir()
    shutil.copy(REPO_ROOT / DOC_RELPATH, tmp_path / DOC_RELPATH)
    return tmp_path


def doc_text() -> str:
    """Return the committed contract doc."""
    return (REPO_ROOT / DOC_RELPATH).read_text(encoding="utf-8")


def examples_region() -> str:
    """Return the text between the example markers in the committed doc."""
    text = doc_text()
    return text.split(EXAMPLES_START)[1].split(EXAMPLES_END)[0]


def section(heading: str) -> str:
    """Return the body of the doc section that starts with ``heading``."""
    text = doc_text()
    start = text.index(f"\n{heading}\n") + len(heading) + 2
    match = re.search(r"^## ", text[start:], flags=re.MULTILINE)
    return text[start : start + match.start()] if match else text[start:]


def test_check_passes_on_fresh_tree():
    """The repository itself has no stale artefacts."""
    assert export_c2_contract.main(["--check", "--root", str(REPO_ROOT)]) == 0


def test_write_is_idempotent(tmp_path):
    """Writing twice changes nothing the second time."""
    root = make_root(tmp_path)
    doc = root / DOC_RELPATH
    text = doc.read_text(encoding="utf-8")
    doc.write_text(text.replace(EXAMPLES_END, f" {EXAMPLES_END}"), encoding="utf-8")
    assert export_c2_contract.stale_artefacts(root) == [doc]
    assert export_c2_contract.write_artefacts(root) == [doc]
    assert export_c2_contract.write_artefacts(root) == []
    assert doc.read_text(encoding="utf-8") == text
    assert export_c2_contract.main(["--check", "--root", str(root)]) == 0


def test_doc_example_block_is_fresh():
    """The committed doc has no stale example block (CONT-10)."""
    assert export_c2_contract.stale_artefacts(REPO_ROOT) == []


def test_any_difference_in_example_block_is_stale(tmp_path):
    """A single extra space inside the example region marks the doc stale."""
    root = make_root(tmp_path)
    doc = root / DOC_RELPATH
    text = doc.read_text(encoding="utf-8")
    doc.write_text(text.replace(EXAMPLES_END, f" {EXAMPLES_END}"), encoding="utf-8")
    assert export_c2_contract.stale_artefacts(root) == [doc]


def test_example_json_blocks_validate_against_the_model():
    """Every fenced json example passes MachineDataRequest and none is missing."""
    blocks = re.findall(r"```json\n(.*?)\n```", examples_region(), flags=re.DOTALL)
    assert len(blocks) == len(c2_examples.example_requests())
    for block in blocks:
        MachineDataRequest.model_validate(json.loads(block))


def test_every_example_shows_its_chunk_id_header():
    """Each request's X-Chunk-Id line appears in the example region."""
    region = examples_region()
    for request in c2_examples.example_requests():
        assert f"X-Chunk-Id: {request.chunk_id}\n" in region


def test_examples_cover_the_contract_cases():
    """The fixture shows imputed, left-missing, clean, flagged and OVERLOAD cases."""
    requests = {r.machine_id: r for r in c2_examples.example_requests()}
    assert list(requests) == ["M001", "M002"]
    readings = [r for request in requests.values() for r in request.readings]
    assert any(
        r.rpm is not None and any(f.action == "imputed" for f in r.quality_flags)
        for r in readings
    )
    assert all(
        r.temperature is None
        and any(
            f.sensor == "temperature" and f.action == "left_missing"
            for f in r.quality_flags
        )
        for r in requests["M001"].readings
    )
    assert any(
        r.quality_flags == [] and r.unusual_operating_condition is False
        for r in readings
    )
    assert any(
        r.quality_flags and r.unusual_operating_condition is None for r in readings
    )
    assert any(r.rpm is not None and r.rpm % 1 != 0 for r in readings)
    assert any(r.operating_mode == "OVERLOAD" for r in readings)
    # Machine-level null: M002's temperature does not fill M001's.
    assert all(r.temperature is not None for r in requests["M002"].readings)


def test_doc_has_the_planned_headings_in_order():
    """The doc has exactly the planned headings, in order."""
    found = re.findall(r"^#{1,2} .*$", doc_text(), flags=re.MULTILINE)
    assert found == HEADINGS


def test_questions_section_asks_questions_a_to_h():
    """The Questions for C2 section lists items (a) to (h)."""
    body = section("## Questions for C2")
    for label in "abcdefgh":
        assert f"- **({label})**" in body


def test_doc_states_delivery_limits_and_pending_approval():
    """The doc promises at-least-once only, mentions restart loss, approval pending."""
    text = doc_text().lower()
    assert "at-least-once" in text
    assert "restart" in text
    assert "exactly-once" not in text.replace("not promise exactly-once", "")
    assert "| c2 approval | pending |" in text


def test_doc_states_that_detector_values_are_placeholders():
    """C2 is told plainly that the detector fields carry placeholder values."""
    body = section("## Placeholders until detectors exist")
    assert "C1 has no anomaly detector and no drift detector yet." in body
    assert "c1-unusual-condition" in body
    assert '"detected": false' in body
    assert '"sensors": []' in body
    assert '"since": null' in body


def test_doc_points_at_the_openapi_spec():
    """The doc names the spec and the staleness check, not the retired v0.1 files."""
    text = doc_text()
    assert "c2-openapi.yaml" in text
    assert "datamodel_code_generator --check" in text
    # Built from parts so a repo-wide search for the retired names stays empty.
    assert "c2-contract.schema" + ".json" not in text
    assert "export_c2" + "_schema" not in text


def test_example_json_blocks_validate_against_the_spec():
    """Every fenced json example is accepted by the OpenAPI request schema."""
    with SPEC_PATH.open(encoding="utf-8") as handle:
        components = yaml.safe_load(handle)["components"]
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/components/schemas/MachineDataRequest", "components": components}
    )
    blocks = re.findall(r"```json\n(.*?)\n```", examples_region(), flags=re.DOTALL)
    assert len(blocks) == len(c2_examples.example_requests())
    for block in blocks:
        assert list(validator.iter_errors(json.loads(block))) == []


def test_doc_has_no_internal_decision_ids():
    """The doc is for the C2 team and carries no internal planning IDs."""
    assert re.search(r"\bD-\d{2}\b", doc_text()) is None


def test_missing_start_marker_is_stale_and_write_refuses(tmp_path):
    """Without the start marker the doc is stale and the tool leaves it untouched."""
    root = make_root(tmp_path)
    doc = root / DOC_RELPATH
    broken = doc.read_text(encoding="utf-8").replace(EXAMPLES_START, "")
    doc.write_text(broken, encoding="utf-8")
    assert root / DOC_RELPATH in export_c2_contract.stale_artefacts(root)
    assert export_c2_contract.main(["--root", str(root)]) == 1
    assert doc.read_text(encoding="utf-8") == broken


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_written_artefacts_are_world_readable(tmp_path):
    """WR-03: atomic writes must not leave the mkstemp default mode 0600."""
    root = make_root(tmp_path)
    doc = root / DOC_RELPATH
    doc.chmod(0o600)
    doc.write_text(
        doc.read_text(encoding="utf-8").replace(EXAMPLES_END, f" {EXAMPLES_END}"),
        encoding="utf-8",
    )
    old_umask = os.umask(0o022)
    try:
        written = export_c2_contract.write_artefacts(root)
    finally:
        os.umask(old_umask)

    assert written == [doc]
    for path in written:
        assert path.stat().st_mode & 0o777 == 0o644
