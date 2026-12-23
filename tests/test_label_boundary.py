"""Only the scoring code may read labels (PRD section 5.5).

import-linter works on whole packages, so this checks the label module itself.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = (
    "packages/telemetry",
    "packages/agent",
    "apps/api",
    "apps/worker",
    "apps/executor",
    "packages/evals/src/nightshift_evals/baselines",
)
LABEL_MODULES = {
    "nightshift_core.label",
    "nightshift_evals.fault_catalogue",
    "nightshift_evals.dataset",
}


def imported_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names.update({module, *(f"{module}.{a.name}" for a in node.names)})
    return names


@pytest.mark.parametrize("directory", FORBIDDEN)
def test_nothing_else_imports_labels(directory: str) -> None:
    files = sorted((ROOT / directory).rglob("*.py"))
    assert files, f"no Python files in {directory}"
    for path in files:
        found = imported_names(path.read_text(encoding="utf-8")) & LABEL_MODULES
        assert not found, f"{path.relative_to(ROOT)} imports {found}"


def test_every_way_to_import_a_label_is_seen() -> None:
    for source in (
        "import nightshift_core.label",
        "import nightshift_core.label as x",
        "from nightshift_core import label",
        "from nightshift_core.label import Label",
    ):
        assert imported_names(source) & LABEL_MODULES


def test_core_never_exports_labels_from_another_module() -> None:
    for path in (ROOT / "packages/core/src/nightshift_core").glob("*.py"):
        if path.name != "label.py":
            source = path.read_text(encoding="utf-8")
            assert not imported_names(source) & LABEL_MODULES
