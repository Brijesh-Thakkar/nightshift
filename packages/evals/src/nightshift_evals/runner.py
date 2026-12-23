"""Run a baseline on every incident of a split.

The baseline gets the open bundle only. The label is used afterwards, for scoring.
"""

import hashlib
import time
from datetime import UTC, datetime

from nightshift_evals.baselines import BASELINES, Baseline
from nightshift_evals.dataset import Dataset
from nightshift_evals.protection import GitState
from nightshift_evals.results import (
    ResultsFile,
    ScoredIncident,
    System,
    dataset_sha256,
)
from nightshift_evals.runs import Run, Stop, Usage
from nightshift_telemetry.bundle import MANIFEST, open_bundle


def run_baseline(name: str, dataset: Dataset, state: GitState) -> ResultsFile:
    """A bundle that can't be read stops everything, so no incident is dropped."""
    created_at = datetime.now(UTC)
    baseline: Baseline = BASELINES[name]
    incidents, runs = [], []
    for item in dataset.items:
        with open_bundle(item.folder) as bundle:
            manifest = (item.folder / MANIFEST).read_bytes()
            started = time.perf_counter()
            diagnosis = baseline(bundle)
            seconds = time.perf_counter() - started
            alert_service = bundle.alert.service
        incidents.append(
            ScoredIncident(
                manifest_sha256=hashlib.sha256(manifest).hexdigest(),
                alert_service=alert_service,
                label=item.label,
            )
        )
        runs.append(
            Run(
                incident_id=item.label.incident_id,
                seed=0,
                stop=Stop.ANSWERED,
                raw_output=diagnosis.model_dump_json(by_alias=True),
                usage=Usage(  # No LLM is called, so these zeros are real.
                    cost_usd=0.0,
                    wall_seconds=seconds,
                    input_tokens=0,
                    output_tokens=0,
                    turns=0,
                ),
            )
        )
    return ResultsFile(
        schema_version="1.0",
        system=System(
            name=name,
            model=None,
            prompt_sha256=None,
            confidence_is_probability=False,
        ),
        split=dataset.split,
        created_at=created_at,
        git_commit=state.commit,
        git_clean=state.clean,
        dataset_sha256=dataset_sha256(incidents),
        seeds=(0,),
        incidents=tuple(incidents),
        runs=tuple(runs),
    )
