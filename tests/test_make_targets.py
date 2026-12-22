"""Checks that `make check`, `make scan` and Dependabot cover both languages."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAKE = shutil.which("make") or "make"

CHECK = [
    "ruff check .",
    "ruff format --check .",
    "mypy",
    "lint-imports",
    "pytest",
    "scripts/npm run lint",
    "scripts/npm run format:check",
    "scripts/npm run types",
    "scripts/npm run build --workspace apps/web",
    "scripts/npm run test --workspaces",
    "tofu -chdir=infra fmt -check",
    "tofu -chdir=infra init -backend=false",
    "tofu -chdir=infra validate",
    "tofu -chdir=infra test",
]
SCAN = [
    "gitleaks git",
    "actionlint",
    "zizmor",
    "--lockfile uv.lock",
    "--lockfile package-lock.json",
    "scripts/npm audit --audit-level=high",
]


def plan(target: str) -> str:
    """Return the commands that make would run, without running them."""
    result = subprocess.run(  # noqa: S603  (fixed arguments)
        [MAKE, "--dry-run", target],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


@pytest.mark.parametrize("command", CHECK)
def test_check_runs(command: str) -> None:
    assert command in plan("check")


@pytest.mark.parametrize("command", SCAN)
def test_scan_runs(command: str) -> None:
    assert command in plan("scan")


def test_the_page_is_built_before_the_worker_is_tested() -> None:
    commands = plan("check")
    build = commands.index("npm run build --workspace apps/web")
    assert build < commands.index("npm run test --workspaces")


def test_worker_types_are_generated_before_they_are_checked() -> None:
    commands = plan("check")
    generate = commands.index("npm run generate --workspace apps/edge")
    assert generate < commands.index("npm run lint")
    assert generate < commands.index("npm run types")


def test_tofu_checks_never_touch_real_state() -> None:
    commands = plan("infra-check")
    for word in ("plan", "apply", "-backend=true", "import"):
        assert f" {word}" not in commands
    assert "-lockfile=readonly" in commands


def test_openapi_also_updates_the_typescript_types() -> None:
    commands = plan("openapi")
    export = commands.index("export_openapi.py")
    assert export < commands.index("npm run generate --workspace apps/web")


@pytest.mark.parametrize(
    "ecosystem", ["uv", "npm", "github-actions", "docker", "opentofu"]
)
def test_dependabot_waits_a_week(ecosystem: str) -> None:
    text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    entries = text.split("  - package-ecosystem: ")[1:]
    found = [entry for entry in entries if entry.splitlines()[0] == ecosystem]
    assert len(found) == 1
    assert re.search(r"^ {4}cooldown:\n {6}default-days: 7$", found[0], re.MULTILINE)
