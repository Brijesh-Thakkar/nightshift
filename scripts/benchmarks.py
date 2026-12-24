"""Build the numbers for GET /api/v1/benchmarks from results/runs (`make benchmarks`).

Everything comes from committed results files. Without any, the list is empty, and the
page says so. Nothing here can add a number of its own.
"""

import json
import sys
from pathlib import Path

from local_postgres import ROOT

from nightshift_api.views import Benchmark, Benchmarks, Interval
from nightshift_evals.results import ResultsError, ResultsFile, load_results
from nightshift_evals.scoring import Metric, rate
from nightshift_evals.statistics import bootstrap_interval

RUNS = ROOT / "results" / "runs"
TARGET = ROOT / "apps" / "api" / "src" / "nightshift_api" / "benchmarks.json"


class BenchmarkError(Exception):
    """A results file can't be shown in public."""


def build(folder: Path = RUNS) -> str:
    try:
        found = [_one(path.name, load_results(path)) for path in _files(folder)]
    except ResultsError as error:
        raise BenchmarkError(str(error)) from None
    content = Benchmarks(benchmarks=tuple(found))
    return json.dumps(content.model_dump(mode="json"), indent=2) + "\n"


def _files(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.json"))


def _one(name: str, file: ResultsFile) -> Benchmark:
    if not file.git_clean:
        raise BenchmarkError(f"{name} was made with uncommitted changes")
    scored = file.scored()
    metrics: dict[str, Interval | None] = {}
    for metric in Metric:
        value, interval = rate(scored, metric), bootstrap_interval(scored, metric)
        metrics[metric.value] = (
            None
            if value is None or interval is None
            else Interval(value=value, low=interval.low, high=interval.high)
        )
    return Benchmark(
        file=name,
        system=file.system.name,
        model=file.system.model,
        split=file.split.value,
        git_commit=file.git_commit,
        dataset_sha256=file.dataset_sha256,
        incidents=len(file.incidents),
        seeds=len(file.seeds),
        runs=len(file.runs),
        metrics=metrics,
    )


if __name__ == "__main__":
    try:
        TARGET.write_text(build(), encoding="utf-8")
    except BenchmarkError as error:
        print(f"benchmarks: {error}", file=sys.stderr)
        sys.exit(1)
    print(f"wrote {TARGET.relative_to(ROOT)} from {len(_files(RUNS))} results files")
