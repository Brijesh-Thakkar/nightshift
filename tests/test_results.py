"""Running, recording and reporting evaluations. All data here is made up."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, NoReturn

import pytest
from bundle_builder import example
from pydantic import ValidationError
from scoring_cases import INCIDENTS, RUNS

from nightshift_evals.__main__ import main
from nightshift_evals.baselines import BASELINES
from nightshift_evals.dataset import (
    DatasetError,
    Split,
    labels_sha256,
    load_split,
)
from nightshift_evals.protection import LOG, TEST_SET, ProtectionError
from nightshift_evals.report import ReportError, build_report
from nightshift_evals.results import (
    ResultsFile,
    ScoredIncident,
    System,
    dataset_sha256,
    load_results,
)

GIT = shutil.which("git") or "git"


def git(repo: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    result = subprocess.run(  # noqa: S603  (fixed program, arguments from this file)
        [GIT, *identity, *arguments],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit(repo: Path, message: str = "x") -> str:
    git(repo, "add", "results")
    git(repo, "commit", "--quiet", "--message", message)
    return git(repo, "rev-parse", "HEAD")


def add_incident(repo: Path, split: str, incident_id: str) -> None:
    folder = repo / "bundles" / split
    example(incident_id).write(folder)
    label = {
        "incident_id": incident_id,
        "kind": "single",
        "faults": [
            {
                "fault_id": "F14",
                "component_id": "inventory",
                "onset": "2026-12-21T10:05:00Z",
                "severity": 0.6,
            }
        ],
        "paths": [["inventory", "checkout", "gateway"]],
        "accepted_actions": [],
        "decoy_change_ids": ["chg_a1"],
        "impact": {"success_drop_points": 7.4, "p95_ratio": 3.1},
        "seed": 1,
    }
    (folder / "labels").mkdir(exist_ok=True)
    (folder / "labels" / f"{incident_id}.json").write_text(json.dumps(label))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with one dev and one test incident, which git ignores."""
    root = tmp_path / "repo"
    (root / "results").mkdir(parents=True)
    git(root, "init", "--quiet")
    (root / ".gitignore").write_text("/bundles/\n", encoding="utf-8")
    (root / "results" / "README.md").write_text("Results\n", encoding="utf-8")
    git(root, "add", ".gitignore")
    commit(root)
    add_incident(root, "dev", "inc_dev1")
    add_incident(root, "test", "inc_test1")
    return root


def run_command(repo: Path, split: str = "dev", *extra: str) -> int:
    return main(["--repo", str(repo), "run", "--split", split, *extra])


def results_in(repo: Path) -> list[Path]:
    return sorted((repo / "results" / "runs").glob("*.json"))


def lock(repo: Path) -> str:
    assert main(["--repo", str(repo), "lock-test-set"]) == 0
    return commit(repo, "lock the test set")


# Results files


def test_dev_run_writes_one_complete_file_for_each_baseline(repo: Path) -> None:
    assert run_command(repo) == 0
    files = [load_results(path) for path in results_in(repo)]
    assert [f.system.name for f in files] == ["b1-simple-rca", "b2-robust-scorer"]
    for file in files:
        assert file.git_commit == git(repo, "rev-parse", "HEAD")
        assert (file.system.model, file.system.prompt_sha256) == (None, None)
        assert file.system.confidence_is_probability is False
        assert file.seeds == (0,)
        assert file.runs[0].raw_output is not None
        assert file.runs[0].usage.cost_usd == 0
        assert (file.runs[0].usage.wall_seconds or 0) > 0
    assert not (repo / LOG).exists()


def test_one_baseline_can_be_run_alone(repo: Path) -> None:
    assert run_command(repo, "dev", "--system", "b1-simple-rca") == 0
    assert len(results_in(repo)) == 1


def test_dev_run_on_changed_code_says_so(repo: Path) -> None:
    (repo / "results" / "README.md").write_text("Changed\n", encoding="utf-8")
    assert run_command(repo) == 0
    assert load_results(results_in(repo)[0]).git_clean is False


def test_a_results_file_is_never_overwritten(repo: Path) -> None:
    assert run_command(repo) == 0
    before = {path: path.read_bytes() for path in results_in(repo)}
    assert run_command(repo) == 0
    assert len(results_in(repo)) == 4
    assert all(path.read_bytes() == content for path, content in before.items())


def example_results(**changes: Any) -> ResultsFile:  # noqa: ANN401
    incidents = tuple(
        ScoredIncident(
            manifest_sha256="ab" * 32, alert_service=i.alert_service, label=i.label
        )
        for i in INCIDENTS
    )
    fields: dict[str, Any] = {
        "schema_version": "1.0",
        "system": System(
            name="made-up",
            model="made-up-model",
            prompt_sha256="cd" * 32,
            confidence_is_probability=True,
        ),
        "split": Split.DEV,
        "created_at": "2026-12-23T10:00:00Z",
        "git_commit": "0" * 40,
        "git_clean": True,
        "dataset_sha256": dataset_sha256(incidents),
        "seeds": (0,),
        "incidents": incidents,
        "runs": tuple(RUNS),
    }
    data = {
        name: getattr(value, "model_dump", lambda value=value, **_: value)(mode="json")
        for name, value in (fields | changes).items()
    }
    for name in ("incidents", "runs"):
        data[name] = [item.model_dump(mode="json") for item in (fields | changes)[name]]
    return ResultsFile.model_validate_json(json.dumps(data))


def test_results_file_keeps_everything_needed_to_repeat_the_scores() -> None:
    file = example_results()
    again = ResultsFile.model_validate_json(file.model_dump_json(by_alias=True))
    assert again == file


@pytest.mark.parametrize(
    "changes",
    [
        {"dataset_sha256": "00" * 32},
        {"seeds": (0, 1)},
        {"runs": tuple(RUNS[:-1])},
        {"runs": (*RUNS, RUNS[0])},
        {"incidents": ()},
        {"git_commit": "main"},
    ],
)
def test_inconsistent_results_file_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        example_results(**changes)


# The report


def saved(folder: Path, name: str, file: ResultsFile) -> Path:
    path = folder / name
    path.write_text(file.model_dump_json(by_alias=True), encoding="utf-8")
    return path


def test_report_shows_the_worked_examples(tmp_path: Path) -> None:
    report = build_report([saved(tmp_path, "a.json", example_results())])
    all_row = next(line for line in report.splitlines() if line.startswith("| all |"))
    cells = [cell.strip() for cell in all_row.strip("|").split("|")]
    assert cells[1].startswith("0.625 (")
    assert cells[1].endswith("), n=8")
    network = next(line for line in report.splitlines() if "family: network" in line)
    assert network.count("not available") == 9
    assert "0.000" not in network
    assert "| provider_error | 1 |" in report
    assert "made-up-model" in report
    assert "cd" * 32 in report
    assert "0.055" in report


def test_report_compares_systems_on_the_same_incidents(tmp_path: Path) -> None:
    failed = tuple(run.model_copy(update={"raw_output": None}) for run in RUNS)
    other = System(
        name="other",
        model=None,
        prompt_sha256=None,
        confidence_is_probability=True,
    )
    paths = [
        saved(tmp_path, "a.json", example_results()),
        saved(tmp_path, "b.json", example_results(system=other, runs=failed)),
    ]
    report = build_report(paths)
    assert "## Comparisons" in report
    # Five wins and no loss: p = 2/32. Overall accuracy has six: 2/64, times two tests.
    assert re.search(r"AC@1 \| \+0\.625 \| 0\.062 \| 0\.062 \|", report)
    assert re.search(r"Overall accuracy \| \+0\.600 \| 0\.031 \| 0\.062 \|", report)
    assert build_report(paths) == report


def test_report_needs_valid_results_files(tmp_path: Path) -> None:
    with pytest.raises(ReportError, match="no results"):
        build_report([])
    broken = tmp_path / "x.json"
    broken.write_text('{"AC@1": 0.99}', encoding="utf-8")
    with pytest.raises(ReportError, match="x.json"):
        build_report([broken])


def test_report_command_reads_only_results_files(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--repo", str(repo), "report"]) == 1
    assert "no results" in capsys.readouterr().err
    assert run_command(repo) == 0
    shutil.rmtree(repo / "bundles")
    capsys.readouterr()
    assert main(["--repo", str(repo), "report"]) == 0
    assert "b2-robust-scorer" in capsys.readouterr().out


# The dataset


def test_every_bundle_needs_its_label_and_the_other_way_round(repo: Path) -> None:
    dev = repo / "bundles" / "dev"
    label = dev / "labels" / "inc_dev1.json"
    label.rename(dev / "labels" / "inc_dev2.json")
    with pytest.raises(DatasetError, match="label"):
        load_split(repo / "bundles", Split.DEV)


def test_label_must_name_its_own_incident(repo: Path) -> None:
    dev = repo / "bundles" / "dev"
    example("inc_dev2").write(dev)
    shutil.copy(dev / "labels" / "inc_dev1.json", dev / "labels" / "inc_dev2.json")
    with pytest.raises(DatasetError, match=r"inc_dev2\.json"):
        load_split(repo / "bundles", Split.DEV)


def test_empty_split_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command(repo, "validation") == 1
    assert "no incidents" in capsys.readouterr().err


# DATA-01


def refused(repo: Path, reason: str, *extra: str, split: str = "test") -> None:
    with pytest.raises(ProtectionError, match=reason):
        main(["--repo", str(repo), "--debug", "run", "--split", split, *extra])
    assert results_in(repo) == []


def test_test_split_needs_the_flag(repo: Path) -> None:
    lock(repo)
    refused(repo, "--allow-test-split")
    assert not (repo / LOG).exists()


def test_test_labels_are_not_even_read_without_the_flag(repo: Path) -> None:
    (repo / "bundles" / "test" / "labels" / "inc_test1.json").write_text("broken")
    refused(repo, "--allow-test-split")


def test_test_split_needs_a_committed_hash(repo: Path) -> None:
    refused(repo, "test-set.json", "--allow-test-split")
    assert main(["--repo", str(repo), "lock-test-set"]) == 0
    refused(repo, "clean", "--allow-test-split")


def test_test_split_needs_the_labels_that_were_hashed(repo: Path) -> None:
    lock(repo)
    path = repo / "bundles" / "test" / "labels" / "inc_test1.json"
    path.write_text(path.read_text().replace("0.6", "0.7"))
    refused(repo, "hash", "--allow-test-split")


def test_test_split_needs_a_clean_tree(repo: Path) -> None:
    lock(repo)
    (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
    refused(repo, "clean", "--allow-test-split")


def test_allowed_test_run_is_logged_with_its_commit(repo: Path) -> None:
    head = lock(repo)
    assert run_command(repo, "test", "--allow-test-split") == 0
    entries = [json.loads(line) for line in (repo / LOG).read_text().splitlines()]
    assert [entry["system"] for entry in entries] == [
        "b1-simple-rca",
        "b2-robust-scorer",
    ]
    assert {entry["git_commit"] for entry in entries} == {head}
    labels = load_split(repo / "bundles", Split.TEST).labels
    assert {entry["labels_sha256"] for entry in entries} == {labels_sha256(labels)}
    # The log has to be committed before the next test run.
    with pytest.raises(ProtectionError, match="clean"):
        main(
            ["--repo", str(repo), "--debug", "run", "--split", "test"]
            + ["--allow-test-split"]
        )


def test_failed_test_run_is_still_logged(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock(repo)

    def crash(_: object) -> NoReturn:
        raise RuntimeError("made up")

    monkeypatch.setitem(BASELINES, "b1-simple-rca", crash)
    with pytest.raises(RuntimeError):
        run_command(repo, "test", "--allow-test-split")
    assert "b1-simple-rca" in (repo / LOG).read_text()


def test_test_incidents_cannot_be_run_as_dev(repo: Path) -> None:
    lock(repo)
    shutil.copytree(repo / "bundles" / "test", repo / "bundles" / "validation")
    refused(repo, "test set", split="validation")


def test_locked_test_set_cannot_be_replaced(repo: Path) -> None:
    lock(repo)
    before = (repo / TEST_SET).read_text()
    add_incident(repo, "test", "inc_test2")
    assert main(["--repo", str(repo), "lock-test-set"]) == 1
    assert (repo / TEST_SET).read_text() == before


def test_locked_file_reveals_no_label(repo: Path) -> None:
    lock(repo)
    data = json.loads((repo / TEST_SET).read_text())
    assert set(data) == {"schema_version", "labels_sha256", "incident_ids"}
