"""Tests for tools/export_c2_schema.py and the committed C2 contract artefacts."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

from validation_service_c1.c2_contract import render_schema

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "tools" / "export_c2_schema.py"

spec = importlib.util.spec_from_file_location("export_c2_schema", SCRIPT)

if spec is None or spec.loader is None:
    raise ImportError(f"Could not load module from {SCRIPT}")

export_c2_schema = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export_c2_schema)

SCHEMA_RELPATH = export_c2_schema.SCHEMA_RELPATH


def make_root(tmp_path: Path) -> Path:
    """Build a temporary repo root holding a copy of the committed schema."""
    (tmp_path / "docs").mkdir()
    shutil.copy(REPO_ROOT / SCHEMA_RELPATH, tmp_path / SCHEMA_RELPATH)
    return tmp_path


def test_committed_schema_matches_model():
    """The committed JSON Schema equals render_schema() byte for byte (CONT-09)."""
    committed = (REPO_ROOT / SCHEMA_RELPATH).read_text(encoding="utf-8")
    assert committed == render_schema()


def test_check_flags_stale_schema(tmp_path):
    """A mutated schema copy is reported stale and --check exits 1."""
    root = make_root(tmp_path)
    schema = root / SCHEMA_RELPATH
    schema.write_text(schema.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert export_c2_schema.stale_artefacts(root) == [root / SCHEMA_RELPATH]
    assert export_c2_schema.main(["--check", "--root", str(root)]) == 1


def test_check_flags_missing_schema(tmp_path):
    """A missing schema is reported stale and --check exits 1."""
    (tmp_path / "docs").mkdir()
    assert export_c2_schema.stale_artefacts(tmp_path) == [tmp_path / SCHEMA_RELPATH]
    assert export_c2_schema.main(["--check", "--root", str(tmp_path)]) == 1


def test_check_passes_on_fresh_tree():
    """The repository itself has no stale artefacts."""
    assert export_c2_schema.main(["--check", "--root", str(REPO_ROOT)]) == 0


def test_write_is_idempotent(tmp_path):
    """Writing twice changes nothing the second time."""
    first = export_c2_schema.write_artefacts(tmp_path)
    assert first == [tmp_path / SCHEMA_RELPATH]
    assert export_c2_schema.write_artefacts(tmp_path) == []
    assert (tmp_path / SCHEMA_RELPATH).read_text(encoding="utf-8") == render_schema()
    assert export_c2_schema.main(["--check", "--root", str(tmp_path)]) == 0


def test_schema_is_deterministic_across_hash_seeds():
    """render_schema() output is identical for PYTHONHASHSEED 0, 1 and 2."""
    code = (
        "import sys; from validation_service_c1.c2_contract import render_schema; "
        "sys.stdout.write(render_schema())"
    )
    outputs = []
    for seed in ("0", "1", "2"):
        result = subprocess.run(
            [sys.executable, "-c", code],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]
