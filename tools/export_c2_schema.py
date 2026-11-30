"""Write or check the generated C2 contract artefacts.

Usage:
    uv run python tools/export_c2_schema.py
        Writes the generated contract artefacts that are missing or stale.
    uv run python tools/export_c2_schema.py --check
        Exits 1 and lists stale artefacts, for CI and pre-commit use.

The JSON Schema comes from ``render_schema()`` in the installed package, so the
committed copy can never drift from the model without a test failing.
"""

import argparse
import os
import tempfile
from pathlib import Path

from validation_service_c1.c2_contract import render_schema

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_RELPATH = Path("docs/c2-contract.schema.json")


def expected_artefacts(root: Path) -> dict[Path, str]:
    """Map each generated artefact path under ``root`` to its expected text.

    Args:
        root: Repository root that holds ``docs/``.

    Returns:
        Absolute artefact path -> the text the file must contain.
    """
    return {root / SCHEMA_RELPATH: render_schema()}


def _is_fresh(path: Path, expected: str) -> bool:
    """Return True when ``path`` exists and holds exactly ``expected``."""
    return path.is_file() and path.read_text(encoding="utf-8") == expected


def stale_artefacts(root: Path) -> list[Path]:
    """List the artefacts that are missing or differ from the expected text.

    Args:
        root: Repository root that holds ``docs/``.

    Returns:
        Stale artefact paths in a stable order.
    """
    return [
        path
        for path, expected in expected_artefacts(root).items()
        if not _is_fresh(path, expected)
    ]


def _write_atomically(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` via a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def write_artefacts(root: Path) -> list[Path]:
    """Write every stale artefact atomically and leave fresh ones untouched.

    Args:
        root: Repository root that holds ``docs/``.

    Returns:
        The paths that were written (empty when everything was fresh).
    """
    written = []
    for path, expected in expected_artefacts(root).items():
        if not _is_fresh(path, expected):
            _write_atomically(path, expected)
            written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    """Run the tool.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        0 on success; 1 when ``--check`` finds stale artefacts.
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Do not write; exit 1 and list stale artefacts.",
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="Repository root (default: this repo)."
    )
    args = parser.parse_args(argv)

    if args.check:
        stale = stale_artefacts(args.root)
        for path in stale:
            print(f"stale: {path.relative_to(args.root)}")
        return 1 if stale else 0

    for path in write_artefacts(args.root):
        print(f"wrote: {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
