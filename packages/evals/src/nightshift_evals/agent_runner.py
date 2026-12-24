"""Run the systems that use an LLM on every incident of a split.

A run gets the open bundle only. The label is used afterwards, for scoring. A run that
failed, was refused or ran out of budget stays in the results and counts as wrong.
"""

import hashlib
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.loop import investigate
from nightshift_agent.method import Method
from nightshift_agent.pace import LocalPace, no_wait
from nightshift_agent.steps import RunResult
from nightshift_agent.store import RunStore, StoreError
from nightshift_evals.dataset import Dataset
from nightshift_evals.protection import GitState
from nightshift_evals.results import (
    ResultsFile,
    ScoredIncident,
    System,
    dataset_sha256,
)
from nightshift_evals.runs import AgentDetails, Run, Stop, Usage
from nightshift_telemetry.bundle import MANIFEST, open_bundle
from nightshift_telemetry.toolbox import open_replay

NANO = 10**9
MAX_RAW_OUTPUT = 200_000


class BudgetError(Exception):
    """The command could cost more than it may."""


def check_budget(runs: int, max_usd: Decimal) -> None:
    """Refuse to start if all runs together could pass the limit.

    No run can pass its own limit, so nothing has to be stopped halfway. A half-finished
    evaluation would have cost money and couldn't be scored.
    """
    worst = Decimal(runs * Limits().cost_nano) / NANO
    if worst > max_usd:
        raise BudgetError(
            f"{runs} runs could cost up to ${worst:.2f}, but --max-usd is {max_usd}."
            " Allow more, or choose fewer systems or seeds"
        )


def open_session(folder: Path, code: str) -> None:
    """A session can only be continued by the code that started it."""
    path = folder / "code.txt"
    if path.exists():
        if path.read_text(encoding="utf-8") != code:
            raise StoreError(f"session {folder.name} was started by other code")
        return
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")


def run_system(
    method: Method,
    gateway: Gateway,
    dataset: Dataset,
    state: GitState,
    store: RunStore,
    seeds: int,
    pace: LocalPace | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> ResultsFile:
    """`seeds` only repeats the runs. No provider lets us set a real seed.

    With `pace`, each run starts when the requests of the one before no longer count.
    Otherwise its place in the list would decide how much of its time it spends waiting.
    """
    created_at = datetime.now(UTC)
    incidents, runs = [], []
    for item in dataset.items:
        with open_bundle(item.folder) as bundle:
            alert_service = bundle.alert.service
        manifest = (item.folder / MANIFEST).read_bytes()
        incidents.append(
            ScoredIncident(
                manifest_sha256=hashlib.sha256(manifest).hexdigest(),
                alert_service=alert_service,
                label=item.label,
            )
        )
        for seed in range(seeds):
            run_id = f"{method.name}-{item.label.incident_id}-{seed}"
            if pace is not None:
                sleep(pace.rest())
            with open_replay(item.folder) as toolbox:
                result = investigate(
                    method, gateway, toolbox, store, run_id, pace=pace or no_wait
                )
            print(f"{run_id}: {result.stop.value} {result.detail}".rstrip(), flush=True)
            runs.append(_as_run(item.label.incident_id, seed, result))
    return ResultsFile(
        schema_version="1.0",
        system=System(
            name=method.name,
            model=gateway.model,
            prompt_sha256=method.prompt_sha256,
            confidence_is_probability=True,
        ),
        split=dataset.split,
        created_at=created_at,
        git_commit=state.commit,
        git_clean=state.clean,
        dataset_sha256=dataset_sha256(incidents),
        seeds=tuple(range(seeds)),
        incidents=tuple(incidents),
        runs=tuple(runs),
    )


def _as_run(incident_id: str, seed: int, result: RunResult) -> Run:
    raw, spent = result.raw_output, result.spent
    return Run(
        incident_id=incident_id,
        seed=seed,
        stop=Stop(result.stop.value),
        raw_output=None if raw is None else raw[:MAX_RAW_OUTPUT],
        usage=Usage(
            cost_usd=spent.cost_nano / NANO,
            wall_seconds=spent.seconds,
            input_tokens=spent.input_tokens,
            output_tokens=spent.output_tokens,
            turns=spent.turns,
        ),
        agent=AgentDetails(
            detail=result.detail,
            verification=result.verification,
            reasons=result.reasons,
            second_read=result.second_read,
            calls=result.calls,
        ),
    )
