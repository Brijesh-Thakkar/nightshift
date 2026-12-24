"""Checks that the repository rules and layout from docs/PRD.md stay in place."""

import hashlib
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PRD_SHA256 = "6e414195c8dd37edf47f601bfd7aab0ed31d7b5ac680641ad189aaa8f43f42a4"

DIRECTORIES = (
    "apps/api",
    "apps/worker",
    "apps/edge",
    "apps/web",
    "apps/executor",
    "packages/core",
    "packages/telemetry",
    "packages/agent",
    "packages/evals",
    "packages/runs",
    "lab/services",
    "lab/deploy",
    "lab/faults",
    "lab/recorder",
    "infra",
    "results",
    "docs/adr",
    "docs/learning",
    "docs/runbooks",
)

CLAUDE_HEADINGS = (
    "Scope",
    "Layout",
    "Commands",
    "Coding rules",
    "Commit rules",
    "Non-negotiables",
)


def read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    """Return the text after the line `start`, up to a line starting with `end`."""
    _, found, rest = f"\n{text}\n".partition(f"\n{start}\n")
    if not found:
        raise AssertionError(f"line not found: {start!r}")
    return rest.partition(f"\n{end}")[0]


def numbered_items(text: str) -> list[tuple[int, str]]:
    return [
        (int(number), item)
        for number, item in re.findall(r"^(\d+)\. (.+)$", text, re.MULTILINE)
    ]


def is_ignored(relative_path: str) -> bool:
    """Ask git whether the repository's ignore rules match a path.

    --no-index makes git judge the rules alone, even for tracked files.
    """
    git = shutil.which("git")
    if git is None:
        raise AssertionError("git is not installed")
    # S603: the command is fixed and every path comes from this file.
    result = subprocess.run(  # noqa: S603
        [git, "check-ignore", "--quiet", "--no-index", relative_path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise AssertionError(f"git check-ignore failed: {result.stderr}")
    return result.returncode == 0


class PrdTest(unittest.TestCase):
    def test_prd_is_unchanged(self) -> None:
        digest = hashlib.sha256((ROOT / "docs/PRD.md").read_bytes()).hexdigest()
        self.assertEqual(digest, PRD_SHA256)


class LayoutTest(unittest.TestCase):
    def test_every_directory_has_a_non_empty_readme(self) -> None:
        for directory in DIRECTORIES:
            with self.subTest(directory=directory):
                self.assertTrue((ROOT / directory).is_dir(), "directory is missing")
                readme = ROOT / directory / "README.md"
                self.assertTrue(readme.is_file(), "README.md is missing")
                self.assertTrue(
                    readme.read_text(encoding="utf-8").strip(), "README.md is empty"
                )


class ClaudeMdTest(unittest.TestCase):
    def test_has_required_headings(self) -> None:
        headings = re.findall(r"^## (.+)$", read("CLAUDE.md"), re.MULTILINE)
        for heading in CLAUDE_HEADINGS:
            with self.subTest(heading=heading):
                self.assertIn(heading, headings)

    def test_non_negotiables_match_the_prd(self) -> None:
        expected = numbered_items(
            between(read("docs/PRD.md"), "**Ten non-negotiables**", "---")
        )
        self.assertEqual([number for number, _ in expected], list(range(1, 11)))
        actual = numbered_items(between(read("CLAUDE.md"), "## Non-negotiables", "## "))
        self.assertEqual(actual, expected)


class GitignoreTest(unittest.TestCase):
    def test_env_file_is_ignored(self) -> None:
        self.assertTrue(is_ignored(".env"))

    def test_env_example_is_not_ignored(self) -> None:
        # Without a .gitignore nothing is ignored, so this would pass for no reason.
        self.assertTrue((ROOT / ".gitignore").is_file(), ".gitignore is missing")
        self.assertFalse(is_ignored(".env.example"))


class ClaudeSettingsTest(unittest.TestCase):
    def test_repository_boundary_and_sandbox_stay_on(self) -> None:
        settings = json.loads(read(".claude/settings.json"))
        permissions = settings["permissions"]
        self.assertIs(permissions["blockReadsOutsideWorkingDirectories"], True)
        self.assertIs(permissions["blockWritesOutsideWorkingDirectories"], True)
        self.assertIs(settings["sandbox"]["enabled"], True)
        self.assertIs(settings["sandbox"]["allowUnsandboxedCommands"], False)


if __name__ == "__main__":
    unittest.main()
