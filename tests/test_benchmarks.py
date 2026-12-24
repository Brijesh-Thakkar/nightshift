"""The public numbers come from committed results files, and from nothing else."""

import json
from pathlib import Path

import benchmarks
import pytest
from test_results import example_results

from nightshift_evals.results import save_results


def test_the_committed_numbers_are_up_to_date() -> None:
    """Run `make benchmarks` after adding a results file."""
    assert benchmarks.TARGET.read_text(encoding="utf-8") == benchmarks.build()


def test_no_results_give_no_numbers(tmp_path: Path) -> None:
    assert json.loads(benchmarks.build(tmp_path)) == {"benchmarks": []}


def test_a_results_file_becomes_intervals(tmp_path: Path) -> None:
    file = example_results()
    path = save_results(tmp_path, file.model_copy(update={"git_clean": True}))
    [found] = json.loads(benchmarks.build(tmp_path))["benchmarks"]
    assert found["file"] == path.name
    assert found["runs"] == len(file.runs)
    measured = [value for value in found["metrics"].values() if value]
    assert measured
    for value in measured:
        assert value["low"] <= value["value"] <= value["high"]
    # Labels are in the results file, and must not get out this way.
    assert "inc_" not in json.dumps(found)


def test_uncommitted_code_gives_no_public_number(tmp_path: Path) -> None:
    save_results(tmp_path, example_results().model_copy(update={"git_clean": False}))
    with pytest.raises(benchmarks.BenchmarkError, match="uncommitted"):
        benchmarks.build(tmp_path)
