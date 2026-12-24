"""Protect the test set from being used by accident or in secret (DATA-01).

A run on the test split needs an explicit flag, a clean git tree, and labels whose
hash was committed before. It is logged before it starts, so a run that fails or is
stopped leaves a trace too. The log changes the tree, so it has to be committed
before the next test run.

This stops mistakes. It can't stop somebody who changes this code.
"""

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from pydantic import Field

from nightshift_core.model import IncidentId, SchemaVersion, Sha256, StrictModel
from nightshift_evals.dataset import Dataset, Split, labels_sha256, load_split

TEST_SET = Path("results/test-set.json")
LOG = Path("results/test-runs.jsonl")
FLAG = "--allow-test-split"


class ProtectionError(Exception):
    """The run isn't allowed."""


class TestSet(StrictModel):
    """What is committed about the test set. The labels themselves stay private."""

    __test__ = False  # Its name makes pytest take it for a test.

    schema_version: SchemaVersion
    labels_sha256: Sha256
    incident_ids: Annotated[tuple[IncidentId, ...], Field(min_length=1)]


@dataclass(frozen=True)
class GitState:
    commit: str
    clean: bool


def git_state(repo: Path) -> GitState:
    """New files make the tree unclean too, because Python could import them."""
    status = _git(repo, "status", "--porcelain", "--untracked-files=all")
    return GitState(_git(repo, "rev-parse", "HEAD").strip(), not status.strip())


def code_version(repo: Path) -> str:
    """Name the committed code of the packages. Committing results doesn't change it."""
    tree = _git(repo, "ls-tree", "HEAD", "packages").strip()
    return hashlib.sha256(tree.encode()).hexdigest()


def load_allowed(
    repo: Path,
    bundles: Path,
    split: Split,
    systems: Sequence[str],
    allow_test: bool,
    check: Callable[[Dataset], None] = lambda _: None,
) -> tuple[Dataset, GitState]:
    """Load a split if the run is allowed. A test run is logged here.

    `check` can raise an error to stop the run. It is called before anything is logged.
    """
    if split is Split.TEST and not allow_test:
        raise ProtectionError(f"the test split needs {FLAG}")
    state = git_state(repo)
    locked = _committed_test_set(repo)
    if split is not Split.TEST:
        dataset = load_split(bundles, split)
        used = {label.incident_id for label in dataset.labels}
        if locked and used & set(locked.incident_ids):
            raise ProtectionError(f"{split.value} has incidents of the test set")
        check(dataset)
        return dataset, state
    if not state.clean:
        raise ProtectionError("a test run needs a clean git tree. Commit first")
    if locked is None:
        raise ProtectionError(f"commit {TEST_SET} first, with 'lock-test-set'")
    dataset = load_split(bundles, split)
    if _describe(dataset) != locked:
        raise ProtectionError(f"the test labels don't match the hash in {TEST_SET}")
    check(dataset)
    with (repo / LOG).open("a", encoding="utf-8") as log:
        for system in systems:
            entry = {
                "started_at": datetime.now(UTC).isoformat(),
                "git_commit": state.commit,
                "system": system,
                "labels_sha256": locked.labels_sha256,
            }
            log.write(json.dumps(entry) + "\n")
    return dataset, state


def lock_test_set(repo: Path, bundles: Path) -> Path:
    """Write the hash of the test labels. It never replaces an earlier one."""
    text = _describe(load_split(bundles, Split.TEST)).model_dump_json(indent=2) + "\n"
    path = repo / TEST_SET
    if path.exists():
        raise ProtectionError(f"{TEST_SET} exists already and is never replaced")
    path.write_text(text, encoding="utf-8")
    return path


def _describe(dataset: Dataset) -> TestSet:
    return TestSet(
        schema_version="1.0",
        labels_sha256=labels_sha256(dataset.labels),
        incident_ids=tuple(sorted(label.incident_id for label in dataset.labels)),
    )


def _committed_test_set(repo: Path) -> TestSet | None:
    """Read the committed version, because the file on disk could have changed."""
    if not _git(repo, "ls-tree", "--name-only", "HEAD", str(TEST_SET)).strip():
        return None
    return TestSet.model_validate_json(_git(repo, "show", f"HEAD:{TEST_SET}"))


def _git(repo: Path, *arguments: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise ProtectionError("git is not installed")
    result = subprocess.run(  # noqa: S603  (fixed arguments, no shell)
        [git, *arguments], cwd=repo, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise ProtectionError(f"git {arguments[0]} failed: {result.stderr.strip()}")
    return result.stdout
