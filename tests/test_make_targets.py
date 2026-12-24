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
    "coverage run -m pytest",
    "coverage report --include='packages/core/*' --fail-under=85",
    "coverage report --include='packages/telemetry/*' --fail-under=85",
    "coverage report --include='packages/agent/*' --fail-under=85",
    "nightshift_agent/budget.py,packages/agent/src/nightshift_agent/verifier.py'"
    " --fail-under=100",
    "nightshift_telemetry/redaction.py,packages/telemetry/src/nightshift_telemetry/"
    "schema.py' --fail-under=100",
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


def test_eval_commands_never_open_the_test_split() -> None:
    commands = plan("eval-baselines") + plan("eval-agent") + plan("eval-report")
    assert "nightshift_evals run --split dev" in commands
    assert "nightshift_evals run-agent --split dev --seeds 1 --max-usd" in commands
    assert "nightshift_evals report" in commands
    assert "--allow-test-split" not in (ROOT / "Makefile").read_text(encoding="utf-8")


def test_openapi_also_updates_the_typescript_types() -> None:
    commands = plan("openapi")
    export = commands.index("export_openapi.py")
    assert export < commands.index("npm run generate --workspace apps/web")


@pytest.mark.parametrize(
    ("target", "command"),
    [
        ("bootstrap-lab", "scripts/bootstrap.sh lab"),
        ("lab-up", "lab/deploy/cluster.py up"),
        ("lab-status", "lab/deploy/cluster.py status"),
        ("lab-diagnose", "lab/deploy/cluster.py diagnose"),
        ("lab-down", "lab/deploy/cluster.py down"),
        ("lab-smoke", "lab/deploy/smoke.py"),
        ("lab-change", "lab/deploy/changes.py list"),
        ("lab-rules", "lab/deploy/objectives.py"),
        ("lab-traffic", "lab/deploy/traffic.py"),
        ("lab-plan", "lab/faults/incident.py plan --split"),
        ("lab-record", "lab/faults/incident.py record --split"),
        ("lab-report", "lab/faults/incident.py report --split"),
        ("lab-replay", "lab/faults/incident.py replay --raw"),
    ],
)
def test_lab_commands(target: str, command: str) -> None:
    assert command in plan(target)


@pytest.mark.parametrize("target", ["lab-up", "lab-smoke", "lab-diagnose"])
def test_the_lab_installs_only_what_it_needs(target: str) -> None:
    """The six minutes of the lab workflow start before this."""
    assert "--only-group lab" in plan(target)


def test_the_download_needs_the_number_of_a_run() -> None:
    result = subprocess.run(  # noqa: S603  (fixed arguments)
        [MAKE, "bundles-get"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0 and "RUN_ID" in result.stderr


def test_a_repetition_needs_a_file() -> None:
    result = subprocess.run(  # noqa: S603  (fixed arguments)
        [MAKE, "lab-replay"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0 and "RAW" in result.stderr


def test_the_alert_test_uses_the_pinned_prometheus() -> None:
    commands = plan("lab-rules-test")
    assert re.search(
        r"quay\.io/prometheus/prometheus:\S+@sha256:[0-9a-f]{64}", commands
    )
    assert "--network=none" in commands


def test_dependabot_sees_every_folder_with_an_image() -> None:
    text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    entry = text.partition("  - package-ecosystem: docker\n")[2].partition("\n\n")[0]
    listed = set(re.findall(r"^ {6}- (/\S+)$", entry, re.MULTILINE))
    images = {
        f"/{path.parent.relative_to(ROOT)}"
        for folder in ("apps", "lab")
        for path in (ROOT / folder).rglob("*")
        if "node_modules" not in path.parts
        and (
            path.name == "Dockerfile"
            or (path.suffix == ".yaml" and "@sha256:" in path.read_text("utf-8"))
        )
    }
    assert listed == images


@pytest.mark.parametrize(
    "ecosystem", ["uv", "npm", "github-actions", "docker", "opentofu"]
)
def test_dependabot_waits_a_week(ecosystem: str) -> None:
    text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    entries = text.split("  - package-ecosystem: ")[1:]
    found = [entry for entry in entries if entry.splitlines()[0] == ecosystem]
    assert len(found) == 1
    assert re.search(r"^ {4}cooldown:\n {6}default-days: 7$", found[0], re.MULTILINE)


def test_dependabot_skips_only_two_major_updates() -> None:
    """Any other rule would hide updates, so a new one has to change this test."""
    text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    code = "\n".join(lines)
    npm = code.partition("  - package-ecosystem: npm\n")[2].partition("\n\n")[0]
    assert npm.partition("    ignore:\n")[2].splitlines() == [
        '      - dependency-name: "@types/node"',
        '        update-types: ["version-update:semver-major"]',
        "      - dependency-name: typescript",
        '        update-types: ["version-update:semver-major"]',
    ]
    # These are the other ways to leave packages out, here or in another entry.
    assert code.count("ignore") == 1
    for word in ("allow", "exclude", "open-pull-requests-limit"):
        assert word not in code
