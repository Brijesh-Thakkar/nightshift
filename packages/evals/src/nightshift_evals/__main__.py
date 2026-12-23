"""The evaluation commands. `make eval-baselines` and `make eval-report` use them."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from nightshift_evals.baselines import BASELINES
from nightshift_evals.dataset import DatasetError, Split
from nightshift_evals.protection import (
    FLAG,
    ProtectionError,
    load_allowed,
    lock_test_set,
)
from nightshift_evals.report import ReportError, build_report
from nightshift_evals.results import save_results
from nightshift_evals.runner import run_baseline
from nightshift_telemetry.bundle import BundleError

EXPECTED = (BundleError, DatasetError, ProtectionError, ReportError)
RUNS = Path("results/runs")


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nightshift_evals")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--debug", action="store_true", help="show the full error")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the baselines on one split")
    run.add_argument("--split", type=Split, choices=list(Split), required=True)
    run.add_argument("--system", choices=list(BASELINES), action="append")
    run.add_argument(FLAG, action="store_true", dest="allow_test")
    commands.add_parser("report", help="print the report of all results files")
    commands.add_parser("lock-test-set", help="write the hash of the test labels")
    options = parser.parse_args(arguments)
    try:
        _COMMANDS[options.command](options)
    except EXPECTED as error:
        if options.debug:
            raise
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


def _run(options: argparse.Namespace) -> None:
    systems = options.system or list(BASELINES)
    dataset, state = load_allowed(
        options.repo,
        options.repo / "bundles",
        options.split,
        systems,
        options.allow_test,
    )
    for name in systems:
        results = run_baseline(name, dataset, state)
        print(f"wrote {save_results(options.repo / RUNS, results)}")


def _report(options: argparse.Namespace) -> None:
    print(build_report(sorted((options.repo / RUNS).glob("*.json"))), end="")


def _lock(options: argparse.Namespace) -> None:
    print(f"wrote {lock_test_set(options.repo, options.repo / 'bundles')}")


_COMMANDS = {"run": _run, "report": _report, "lock-test-set": _lock}


if __name__ == "__main__":
    sys.exit(main())
