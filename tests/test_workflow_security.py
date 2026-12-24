"""Checks that every GitHub workflow follows the CI rules in SEC-25.

The standard library has no YAML parser, so these checks read lines. They accept
only the plain block style used in this repository and fail on anything else.
zizmor and actionlint do the full parsing in `make workflows`.
"""

import re
import unittest
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

USES_KEY = re.compile(r"""\buses["']?\s*:""")
PINNED_USES = re.compile(
    r"^\s*(?:- )?uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(?:\.\d+)*$"
)
RUN_KEY = re.compile(r"""^(\s*(?:- )?)["']?run["']?\s*:""")


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip())


def code_lines(text: str) -> list[str]:
    """Drop blank lines and lines that hold only a comment."""
    return [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def jobs(text: str) -> dict[str, list[str]]:
    """Return the lines of each job, keyed by job ID."""
    found: dict[str, list[str]] = {}
    inside = False
    current: list[str] = []
    for line in code_lines(text):
        if indent_of(line) == 0:
            inside = line.startswith("jobs:")
        elif inside and indent_of(line) == 2:
            current = found.setdefault(line.strip().rstrip(":"), [])
        elif inside:
            current.append(line)
    return found


def steps(text: str) -> list[list[str]]:
    """Return the lines of each list item that sits below a `steps:` key."""
    found: list[list[str]] = []
    steps_indent: int | None = None
    item_indent: int | None = None
    for line in code_lines(text):
        indent = indent_of(line)
        is_item = line.lstrip().startswith("- ")
        if steps_indent is not None and (
            indent < steps_indent or (indent == steps_indent and not is_item)
        ):
            steps_indent = item_indent = None
        if line.strip() == "steps:":
            steps_indent = indent
        elif steps_indent is not None:
            if is_item and item_indent in (None, indent):
                item_indent = indent
                found.append([line])
            elif found:
                found[-1].append(line)
    return found


def unpinned_actions(text: str) -> list[str]:
    return [
        line.strip()
        for line in code_lines(text)
        if USES_KEY.search(line) and not PINNED_USES.match(line)
    ]


def permission_and_timeout_problems(text: str) -> list[str]:
    problems = []
    if "permissions: {}" not in text.splitlines():
        problems.append("top level: permissions: {} is missing")
    found = jobs(text)
    if not found:
        problems.append("no jobs found")
    for job, lines in found.items():
        if not any(re.match(r"^ {4}permissions:", line) for line in lines):
            problems.append(f"{job}: permissions is missing")
        if not any(re.match(r"^ {4}timeout-minutes: \d+$", line) for line in lines):
            problems.append(f"{job}: timeout-minutes is missing")
    return problems


def forbidden_triggers(text: str) -> list[str]:
    return [name for name in ("pull_request_target", "workflow_run") if name in text]


def checkouts_that_keep_credentials(text: str) -> list[str]:
    checkouts = sum("actions/checkout" in line for line in code_lines(text))
    found = [step for step in steps(text) if "actions/checkout" in "".join(step)]
    if len(found) != checkouts:
        return ["a checkout is written in a style this check can't read"]
    return [
        step[0].strip()
        for step in found
        if "persist-credentials: false" not in [line.strip() for line in step]
    ]


def expressions_in_run(text: str) -> list[str]:
    problems = []
    run_indent: int | None = None
    for line in code_lines(text):
        match = RUN_KEY.match(line)
        if match:
            run_indent = len(match.group(1))
        elif run_indent is not None and indent_of(line) <= run_indent:
            run_indent = None
        if run_indent is not None and "${{" in line:
            problems.append(line.strip())
    return problems


CHECKS: dict[str, Callable[[str], list[str]]] = {
    "actions are pinned": unpinned_actions,
    "permissions and timeouts are set": permission_and_timeout_problems,
    "dangerous triggers are absent": forbidden_triggers,
    "checkouts drop credentials": checkouts_that_keep_credentials,
    "run steps hold no expressions": expressions_in_run,
}

SHA = "0123456789abcdef0123456789abcdef01234567"
GOOD = f"""\
name: sample
on:
  pull_request:
permissions: {{}}
jobs:
  one:
    permissions:
      contents: read
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA} # v1.2.3
        with:
          persist-credentials: false
      - name: build
        run: |
          make build
"""


class WorkflowTest(unittest.TestCase):
    def test_workflows_exist(self) -> None:
        names = {path.name for path in WORKFLOWS.glob("*")}
        self.assertEqual(
            {"ci.yml", "deploy.yml", "lab.yml", "record.yml", "security.yml"}, names
        )

    def test_the_lab_has_no_secrets_and_a_limit(self) -> None:
        text = (WORKFLOWS / "lab.yml").read_text(encoding="utf-8")
        self.assertEqual(["lab"], list(jobs(text)))
        self.assertIn("    timeout-minutes: 30", jobs(text)["lab"])
        self.assertNotIn("secrets", text)
        self.assertNotIn("write", text)
        uses = [line for line in code_lines(text) if USES_KEY.search(line)]
        self.assertEqual(1, len(uses))
        self.assertIn("actions/checkout@", uses[0])

    def test_the_lab_clock_starts_first_and_failures_are_shown(self) -> None:
        text = (WORKFLOWS / "lab.yml").read_text(encoding="utf-8")
        found = ["\n".join(step) for step in steps(text)]
        self.assertIn("LAB_STARTED_AT", found[0])
        order = [
            next(i for i, step in enumerate(found) if f"run: make {name}" in step)
            for name in ("lab-up", "lab-smoke", "lab-diagnose", "lab-down")
        ]
        self.assertEqual(sorted(order), order)
        self.assertIn("if: failure()", found[order[2]])
        self.assertIn("if: always()", found[order[3]])

    def test_the_lab_shows_every_problem_in_one_run(self) -> None:
        """An earlier failure must not hide what the alert test and the scan find."""
        text = (WORKFLOWS / "lab.yml").read_text(encoding="utf-8")
        found = ["\n".join(step) for step in steps(text)]
        self.assertNotIn("continue-on-error", text)
        [rules] = [step for step in found if "make lab-rules-test" in step]
        self.assertIn("!cancelled() && steps.code.outcome == 'success'", rules)
        [scan] = [step for step in found if "scripts/scan_image.sh" in step]
        self.assertIn("!cancelled()", scan)
        # If the start worked, a missing image is an error and not a reason to skip.
        self.assertIn("steps.start.outcome == 'success'", scan)
        self.assertIn("steps.image.outputs.built == 'true'", scan)
        for name in ("code", "start", "image"):
            self.assertEqual(1, sum(f"id: {name}" in step for step in found), name)

    def test_ci_keeps_the_required_jobs(self) -> None:
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.assertEqual(set(jobs(text)), {"check", "scan", "image"})
        for name in ("check", "scan", "image"):
            self.assertIn(f"    name: {name}", jobs(text)[name])

    def test_ci_builds_checks_and_scans_the_image(self) -> None:
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        job = "\n".join(jobs(text).get("image", []))
        places = [
            job.find(command)
            for command in ("docker build", "check_image.sh", "scan_image.sh")
        ]
        self.assertNotIn(-1, places)
        self.assertEqual(places, sorted(places))
        self.assertEqual(3, job.count("for service in api worker; do"))
        self.assertNotIn("secrets.", job)

    def test_every_workflow_passes_every_check(self) -> None:
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            text = path.read_text(encoding="utf-8")
            for name, check in CHECKS.items():
                with self.subTest(workflow=path.name, check=name):
                    self.assertEqual(check(text), [])


class DeployWorkflowTest(unittest.TestCase):
    """Only the deploy job can sign in to Google Cloud (SEC-08, SEC-26)."""

    def setUp(self) -> None:
        path = WORKFLOWS / "deploy.yml"
        self.assertTrue(path.is_file(), "deploy.yml is missing")
        self.text = path.read_text(encoding="utf-8")
        self.lines = code_lines(self.text)

    def test_only_the_deploy_job_can_ask_for_an_identity_token(self) -> None:
        for path in WORKFLOWS.glob("*.y*ml"):
            found = sum(
                "id-token" in line
                for line in code_lines(path.read_text(encoding="utf-8"))
            )
            self.assertEqual(found, 1 if path.name == "deploy.yml" else 0, path.name)
        job = jobs(self.text)["deploy"]
        start = job.index("    permissions:")
        permissions = [line.partition(" #")[0].strip() for line in job[start + 1 :]]
        self.assertEqual(permissions[:2], ["contents: read", "id-token: write"])
        self.assertEqual(indent_of(job[start + 3]), 4)

    def test_it_runs_only_from_main_when_enabled(self) -> None:
        triggers = self.text.partition("\non:\n")[2].partition("\n\n")[0]
        self.assertEqual(
            code_lines(triggers),
            ["  push:", "    branches: [main]", "  workflow_dispatch:"],
        )
        self.assertEqual(set(jobs(self.text)), {"deploy"})
        self.assertIn(
            "    if: vars.DEPLOY_ENABLED == 'true' && github.ref == 'refs/heads/main'",
            jobs(self.text)["deploy"],
        )

    def test_it_needs_the_protected_environment(self) -> None:
        self.assertIn("    environment: production", jobs(self.text)["deploy"])

    def test_a_running_deploy_is_never_cancelled(self) -> None:
        self.assertIn("  group: deploy", self.lines)
        self.assertIn("  cancel-in-progress: false", self.lines)

    def test_it_uses_no_stored_secret_and_no_other_action(self) -> None:
        self.assertNotIn("secrets.", self.text)
        actions = {line.split("@")[0].split()[-1] for line in self.lines if "@" in line}
        self.assertEqual(actions, {"actions/checkout"})

    def test_the_sign_in_files_are_always_deleted(self) -> None:
        last = steps(self.text)[-1]
        self.assertIn("if: always()", [line.strip() for line in last])
        self.assertIn('rm -rf -- "$RUNNER_TEMP/nightshift-deploy"', "".join(last))


class RecordWorkflowTest(unittest.TestCase):
    """The workflow that records incidents, and what its log may show."""

    def setUp(self) -> None:
        self.text = (WORKFLOWS / "record.yml").read_text(encoding="utf-8")
        self.steps = ["\n".join(step) for step in steps(self.text)]

    def step(self, part: str) -> str:
        [found] = [step for step in self.steps if part in step]
        return found

    def test_it_has_no_secrets_and_only_reads(self) -> None:
        self.assertEqual({"plan", "record", "report"}, set(jobs(self.text)))
        self.assertNotIn("secrets", self.text)
        self.assertNotIn("write", self.text)
        for name, lines in jobs(self.text).items():
            place = lines.index("    permissions:")
            self.assertTrue(lines[place + 1].startswith("      contents: read"), name)
            self.assertLessEqual(indent_of(lines[place + 2]), 4, name)
        uses = [line for line in code_lines(self.text) if USES_KEY.search(line)]
        self.assertTrue(all("uses: actions/" in line for line in uses))

    def test_the_test_split_is_no_choice(self) -> None:
        self.assertIn("        options: [pilot, dev, validation]", self.text)

    def test_at_most_six_at_once_and_one_failure_stops_no_other(self) -> None:
        lines = [line.strip() for line in jobs(self.text)["record"]]
        self.assertIn("max-parallel: 6", lines)
        self.assertIn("fail-fast: false", lines)

    def test_bundles_and_labels_are_apart_and_kept_for_three_days(self) -> None:
        bundle = self.step("name: bundle-${{ matrix.number }}")
        label = self.step("name: label-${{ matrix.number }}")
        self.assertIn("path: recorded/bundles\n", bundle)
        self.assertIn("path: recorded/private\n", label)
        for step in (bundle, label):
            self.assertIn("retention-days: 3", step)
        self.assertIn("if: always()", label)
        self.assertNotIn("always()", bundle)

    def test_raw_answers_are_kept_only_of_the_sample_and_the_pilot(self) -> None:
        raw = self.step("name: raw-${{ matrix.number }}")
        self.assertIn("path: recorded/raw/*.zip\n", raw)
        self.assertIn("retention-days: 3", raw)
        self.assertIn(
            "if: ${{ always() && (env.SPLIT == 'pilot' || env.SPLIT == 'sample') }}",
            raw,
        )

    def test_the_details_of_the_dataset_never_reach_the_log(self) -> None:
        diagnose = self.step("make lab-diagnose")
        self.assertIn("recorded/private/diagnose.txt", diagnose)
        self.assertIn("if: failure()", diagnose)
        self.assertLess(
            self.steps.index(diagnose),
            self.steps.index(self.step("name: label-${{ matrix.number }}")),
        )
        self.assertIn("if: always()", self.step("make lab-down"))

    def test_the_report_runs_after_every_failure(self) -> None:
        self.assertIn("    needs: [plan, record]", jobs(self.text)["report"])
        self.assertIn(
            "    if: ${{ !cancelled() && needs.plan.result == 'success' }}",
            jobs(self.text)["report"],
        )


class CheckTest(unittest.TestCase):
    """The checks themselves must catch each bad pattern."""

    def test_good_sample_passes(self) -> None:
        for name, check in CHECKS.items():
            with self.subTest(check=name):
                self.assertEqual(check(GOOD), [])

    def test_bad_samples_fail(self) -> None:
        pinned = f"actions/checkout@{SHA} # v1.2.3"
        samples = (
            ("actions are pinned", pinned, "actions/checkout@v1"),
            ("actions are pinned", pinned, f"actions/checkout@{SHA}"),
            ("actions are pinned", f"uses: {pinned}", '"uses": a/b@v1'),
            ("permissions and timeouts are set", "permissions: {}", ""),
            ("permissions and timeouts are set", "    timeout-minutes: 10\n", ""),
            (
                "permissions and timeouts are set",
                "    permissions:\n      contents: read\n",
                "",
            ),
            (
                "dangerous triggers are absent",
                "  pull_request:",
                "  pull_request_target:",
            ),
            ("dangerous triggers are absent", "  pull_request:", "  workflow_run:"),
            (
                "checkouts drop credentials",
                "persist-credentials: false",
                "persist-credentials: true",
            ),
            (
                "checkouts drop credentials",
                "          persist-credentials: false\n",
                "",
            ),
            ("run steps hold no expressions", "make build", "echo ${{ github.ref }}"),
            (
                "run steps hold no expressions",
                "run: |\n          make build",
                "run: echo ${{ github.ref }}",
            ),
        )
        for name, old, new in samples:
            with self.subTest(check=name, replaced=old, by=new):
                self.assertIn(old, GOOD)
                self.assertNotEqual(CHECKS[name](GOOD.replace(old, new)), [])


if __name__ == "__main__":
    unittest.main()
