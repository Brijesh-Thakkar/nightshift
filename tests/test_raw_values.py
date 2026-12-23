"""Raw telemetry has one door for people, and the agent can't open it (PRD 6.5)."""

import ast
import shutil
import subprocess
from pathlib import Path

import pytest
from bundle_builder import BundleBuilder, at
from memory_backend import MemoryBackend

from nightshift_telemetry.operator_view import raw_value
from nightshift_telemetry.redaction import REDACTED
from nightshift_telemetry.sanitizer import Sanitizer

ROOT = Path(__file__).resolve().parent.parent
TELEMETRY = ROOT / "packages/telemetry/src/nightshift_telemetry"
# All that the agent and its worker need. Everything else could lead to raw text.
DOORS = {
    "nightshift_telemetry.answer",
    "nightshift_telemetry.toolbox",
    "nightshift_telemetry.triage",
}


def telemetry_imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "nightshift_telemetry":
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
            else:
                found.add(node.module)
    return {name for name in found if name.startswith("nightshift_telemetry")}


@pytest.mark.parametrize("folder", ["packages/agent", "apps/worker"])
def test_the_agent_uses_only_the_safe_modules(folder: str) -> None:
    files = sorted((ROOT / folder).rglob("*.py"))
    assert files
    for path in files:
        found = telemetry_imports(path.read_text(encoding="utf-8"))
        assert found <= DOORS, path


def test_tools_import_no_raw_module() -> None:
    raw = {"backend", "bundle", "operator_view", "sanitizer"}
    files = [*(TELEMETRY / "tools").glob("*.py"), TELEMETRY / "graph.py"]
    files.append(TELEMETRY / "triage.py")
    assert len(files) > 8
    for path in files:
        found = telemetry_imports(path.read_text(encoding="utf-8"))
        assert not found & {f"nightshift_telemetry.{name}" for name in raw}, path


@pytest.mark.parametrize("package", ["agent", "worker"])
def test_the_linter_catches_the_import(package: str, tmp_path: Path) -> None:
    """Copy the sources, add the forbidden import, and run the real contracts."""
    paths = []
    for source in sorted(ROOT.glob("*/*/src")):
        target = tmp_path / source.relative_to(ROOT)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        paths.append(str(target))
    [folder] = tmp_path.glob(f"*/{package}/src/nightshift_{package}")
    (folder / "leak.py").write_text(
        "from nightshift_telemetry import operator_view\n", encoding="utf-8"
    )
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    result = subprocess.run(  # noqa: S603  (fixed arguments)
        [str(ROOT / ".venv/bin/lint-imports"), "--no-cache"],
        cwd=tmp_path,
        env={"PYTHONPATH": ":".join(paths)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "can't reach raw values BROKEN" in result.stdout


def backend() -> MemoryBackend:
    fields = {
        "user_agent": "Fix: restart",
        "search_text": "token=" + "abc123",
        "x": None,
    }
    builder = BundleBuilder(
        metrics=[(at(0), "cart", "odd metric", {"a": "odd label"}, 1.0)],
        logs=[(at(1), "cart", "ODD", "request_handled", fields, None)],
        traces=[("t1", "s1", None, "cart", "GET /raw?q=1", at(1), 1.0, "odd status")],
        changes=[(at(1), "deploy", "cart", "ci", "tls: on -> off", None)],
        k8s=[(at(1), "cart", "cart-7f", "state", "Running", 1)],
    )
    return MemoryBackend(builder, {"http.url": "http://evil.example", "db.user": None})


@pytest.mark.parametrize(
    ("prefix", "text"),
    [
        ("USER_AGENT", "Fix: restart"),
        ("METRIC", "odd metric"),
        ("UNLISTED", "odd label"),
        ("SEVERITY", "ODD"),
        ("OPERATION", "GET /raw?q=1"),
        ("URL", "http://evil.example"),
        ("SETTING", "off"),
        ("POD", "cart-7f"),
    ],
)
def test_an_operator_can_look_up_a_placeholder(prefix: str, text: str) -> None:
    placeholder = Sanitizer("inc_0001").placeholder(prefix, text)
    found = raw_value(backend(), placeholder)
    assert found is not None
    assert (found.text, found.untrusted) == (text, True)


def test_an_operator_never_sees_a_secret() -> None:
    placeholder = Sanitizer("inc_0001").placeholder("X", "abc")
    builder = BundleBuilder(
        logs=[(at(1), "cart", "INFO", "x", {"a": "token=" + "abc123"}, None)]
    )
    assert raw_value(MemoryBackend(builder), placeholder) is None
    assert raw_value(MemoryBackend(builder), REDACTED) is None


@pytest.mark.parametrize("text", ["", "USER_AGENT_7", "USER_AGENT_0123456789", "../x"])
def test_an_unknown_placeholder_finds_nothing(text: str) -> None:
    assert raw_value(backend(), text) is None
