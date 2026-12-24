"""The evaluation commands, which `make eval-…` uses."""

import argparse
import os
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from nightshift_agent.gateway.connect import GatewayError, connect
from nightshift_agent.pace import LocalPace
from nightshift_agent.store import FileStore, StoreError
from nightshift_evals.agent_runner import (
    BudgetError,
    check_budget,
    open_session,
    run_system,
)
from nightshift_evals.baselines import BASELINES
from nightshift_evals.dataset import DatasetError, Split
from nightshift_evals.protection import (
    FLAG,
    ProtectionError,
    code_version,
    load_allowed,
    lock_test_set,
)
from nightshift_evals.report import ReportError, build_report
from nightshift_evals.results import save_results
from nightshift_evals.runner import run_baseline
from nightshift_evals.systems import SYSTEMS
from nightshift_telemetry.bundle import BundleError

EXPECTED = (
    BudgetError,
    BundleError,
    DatasetError,
    GatewayError,
    ProtectionError,
    ReportError,
    StoreError,
)
RUNS = Path("results/runs")
SESSIONS = Path(".cache/agent-runs")


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nightshift_evals")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--debug", action="store_true", help="show the full error")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the baselines on one split")
    run.add_argument("--split", type=Split, choices=list(Split), required=True)
    run.add_argument("--system", choices=list(BASELINES), action="append")
    run.add_argument(FLAG, action="store_true", dest="allow_test")
    agent = commands.add_parser("run-agent", help="run the systems that use an LLM")
    agent.add_argument("--split", type=Split, choices=list(Split), required=True)
    agent.add_argument("--system", choices=list(SYSTEMS), action="append")
    agent.add_argument("--seeds", type=_seeds, default=1, help="runs of each incident")
    agent.add_argument(
        "--max-usd", type=_amount, required=True, help="limit of the whole command"
    )
    # A little below what is reported for the free tier. 0 is for a paid key.
    agent.add_argument(
        "--requests-per-minute", type=_limit, default=10, help="0 means no limits"
    )
    agent.add_argument("--tokens-per-minute", type=_limit, default=200_000)
    agent.add_argument("--session", type=_session, help="continue a stopped command")
    agent.add_argument(FLAG, action="store_true", dest="allow_test")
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


def _run_agent(options: argparse.Namespace) -> None:
    gateway = connect(os.environ)
    systems = [SYSTEMS[name] for name in options.system or SYSTEMS]
    dataset, state = load_allowed(
        options.repo,
        options.repo / "bundles",
        options.split,
        [method.name for method in systems],
        options.allow_test,
        lambda found: check_budget(
            len(found.items) * len(systems) * options.seeds, options.max_usd
        ),
    )
    session = options.session or datetime.now(UTC).strftime("%Y%m%dt%H%M%S%f")
    folder = options.repo / SESSIONS / session
    open_session(folder, code_version(options.repo))
    print(f"If this stops, continue it with --session {session}", flush=True)
    pace = (
        LocalPace(options.requests_per_minute, options.tokens_per_minute)
        if options.requests_per_minute
        else None
    )
    for method in systems:
        store = FileStore(folder / options.split.value)
        results = run_system(
            method, gateway, dataset, state, store, options.seeds, pace
        )
        print(f"wrote {save_results(options.repo / RUNS, results)}", flush=True)


def _report(options: argparse.Namespace) -> None:
    print(build_report(sorted((options.repo / RUNS).glob("*.json"))), end="")


def _lock(options: argparse.Namespace) -> None:
    print(f"wrote {lock_test_set(options.repo, options.repo / 'bundles')}")


def _amount(text: str) -> Decimal:
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("must be an amount in dollars") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return amount


def _limit(text: str) -> int:
    if not re.fullmatch(r"\d{1,9}", text):
        raise argparse.ArgumentTypeError("must be a whole number")
    return int(text)


def _seeds(text: str) -> int:
    if not re.fullmatch(r"[1-9]|1\d|20", text):
        raise argparse.ArgumentTypeError("must be from 1 to 20")
    return int(text)


def _session(text: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", text):
        raise argparse.ArgumentTypeError("has only small letters, digits and -")
    return text


_COMMANDS = {
    "run": _run,
    "run-agent": _run_agent,
    "report": _report,
    "lock-test-set": _lock,
}


if __name__ == "__main__":
    sys.exit(main())
