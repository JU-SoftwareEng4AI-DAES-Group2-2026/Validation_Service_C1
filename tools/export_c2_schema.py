"""Write or check the generated C2 contract artefacts.

Usage:
    uv run python tools/export_c2_schema.py
        Writes the generated contract artefacts that are missing or stale.
    uv run python tools/export_c2_schema.py --check
        Exits 1 and lists stale artefacts, for CI and pre-commit use.

The JSON Schema comes from ``render_schema()`` in the installed package, and the
example block in docs/c2-contract.md from tools/c2_examples.py, so the committed
copies can never drift from the model and builder without a test failing. The
prose of the doc is written by hand; only the region between the two example
markers is replaced.
"""

import argparse
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from validation_service_c1.c2_contract import render_schema

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_RELPATH = Path("docs/c2-contract.schema.json")
DOC_RELPATH = Path("docs/c2-contract.md")
EXAMPLES_START = "<!-- c2-examples:start -->"
EXAMPLES_END = "<!-- c2-examples:end -->"
# Always taken from this tool's own directory; --root only locates the artefacts.
EXAMPLES_SCRIPT = Path(__file__).resolve().parent / "c2_examples.py"


def load_examples_module() -> ModuleType:
    """Load tools/c2_examples.py by file path (it is not an importable package).

    Returns:
        The loaded module.

    Raises:
        ImportError: If the script cannot be loaded.
    """
    spec = importlib.util.spec_from_file_location("c2_examples", EXAMPLES_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module from {EXAMPLES_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def doc_marker_problem(root: Path) -> str | None:
    """Describe why the doc cannot take the example block, or None if it can.

    Args:
        root: Repository root that holds ``docs/``.

    Returns:
        A message naming the missing file or marker, else None.
    """
    doc = root / DOC_RELPATH
    if not doc.is_file():
        return f"{DOC_RELPATH} is missing"
    text = doc.read_text(encoding="utf-8")
    for marker in (EXAMPLES_START, EXAMPLES_END):
        if text.count(marker) != 1:
            return f"{DOC_RELPATH} needs exactly one {marker}"
    if text.index(EXAMPLES_START) > text.index(EXAMPLES_END):
        return f"{DOC_RELPATH} has the example markers in the wrong order"
    return None


def _doc_with_examples(root: Path) -> str:
    """Return the doc text with the example region freshly rendered."""
    text = (root / DOC_RELPATH).read_text(encoding="utf-8")
    head, _, rest = text.partition(EXAMPLES_START)
    _, _, tail = rest.partition(EXAMPLES_END)
    block = load_examples_module().render_examples_block()
    return f"{head}{EXAMPLES_START}{block}{EXAMPLES_END}{tail}"


def expected_artefacts(root: Path) -> dict[Path, str]:
    """Map each generated artefact path under ``root`` to its expected text.

    Args:
        root: Repository root that holds ``docs/``.

    Returns:
        Absolute artefact path -> the text the file must contain. The doc is
        left out when it or one of its markers is missing (see
        ``doc_marker_problem``); it is then reported stale by
        ``stale_artefacts``.
    """
    artefacts = {root / SCHEMA_RELPATH: render_schema()}
    if doc_marker_problem(root) is None:
        artefacts[root / DOC_RELPATH] = _doc_with_examples(root)
    return artefacts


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
    stale = [
        path
        for path, expected in expected_artefacts(root).items()
        if not _is_fresh(path, expected)
    ]
    if doc_marker_problem(root) is not None:
        stale.append(root / DOC_RELPATH)
    return stale


def _write_atomically(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` via a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        # mkstemp creates the file as 0600 and os.replace would keep that, leaving
        # the docs unreadable to other users (bind mounts, CI as another uid).
        # Use the mode a plain open() would give: 0666 minus the umask.
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temp_name, 0o666 & ~umask)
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

    problem = doc_marker_problem(args.root)
    if problem is not None:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    for path in write_artefacts(args.root):
        print(f"wrote: {path.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
