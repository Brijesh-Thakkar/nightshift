"""The results file: everything needed to repeat the scores (PRD section 8.1).

It holds the raw output of every run and the labels they were scored against, so a
report needs no other input. It holds no scores, because those are always computed.
"""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, ValidationError, model_validator

from nightshift_core.components import ComponentId
from nightshift_core.label import Label
from nightshift_core.model import SchemaVersion, Sha256, StrictModel, UtcTime
from nightshift_evals.dataset import Split, canonical_sha256
from nightshift_evals.runs import Run
from nightshift_evals.scoring import Incident, ScoredRun, ScoringError, score


class ResultsError(Exception):
    """The file isn't a valid results file."""


class System(StrictModel):
    """`model` and `prompt_sha256` are null for a system that uses no LLM."""

    name: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    model: Annotated[str, Field(min_length=1, max_length=100)] | None
    prompt_sha256: Sha256 | None
    confidence_is_probability: bool


class ScoredIncident(StrictModel):
    """`manifest_sha256` covers the whole bundle: the manifest lists every hash."""

    manifest_sha256: Sha256
    alert_service: ComponentId
    label: Label


class ResultsFile(StrictModel):
    schema_version: SchemaVersion
    system: System
    split: Split
    created_at: UtcTime
    git_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    git_clean: bool
    dataset_sha256: Sha256
    seeds: Annotated[tuple[int, ...], Field(min_length=1, max_length=20)]
    incidents: Annotated[
        tuple[ScoredIncident, ...], Field(min_length=1, max_length=1000)
    ]
    runs: Annotated[tuple[Run, ...], Field(min_length=1, max_length=20_000)]

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        if self.dataset_sha256 != dataset_sha256(self.incidents):
            raise ValueError("the incidents don't match dataset_sha256")
        if set(self.seeds) != {run.seed for run in self.runs}:
            raise ValueError("the runs don't have the listed seeds")
        try:
            self.scored()
        except ScoringError as error:
            raise ValueError(str(error)) from error
        return self

    def scored(self) -> list[ScoredRun]:
        return score(
            [Incident(item.label, item.alert_service) for item in self.incidents],
            self.runs,
            confidence_is_probability=self.system.confidence_is_probability,
        )


def dataset_sha256(incidents: Sequence[ScoredIncident]) -> str:
    ordered = sorted(incidents, key=lambda item: item.label.incident_id)
    return canonical_sha256(ordered)


def load_results(path: Path) -> ResultsFile:
    try:
        return ResultsFile.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise ResultsError(f"{path.name} is not a valid results file") from error


def save_results(folder: Path, results: ResultsFile) -> Path:
    """Write a new file. An existing one is never replaced."""
    data = results.model_dump(mode="json", by_alias=True)
    text = json.dumps(data, indent=1, allow_nan=False) + "\n"
    stamp = results.created_at.strftime("%Y%m%dT%H%M%S%f")
    digest = hashlib.sha256(text.encode()).hexdigest()[:8]
    path = folder / f"{results.split.value}-{results.system.name}-{stamp}-{digest}.json"
    folder.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        file.write(text)
    return path
