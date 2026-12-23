"""Score answers against labels, exactly as docs/scoring.md describes.

The ungrounded diagnosis rate follows OpenRCA 2.0, https://arxiv.org/abs/2606.27154:
the right component without a valid causal path isn't a grounded answer.

Every metric is a sum divided by a count of runs. Keeping both parts for each run
lets the bootstrap resample whole incidents, also for rates with a changing
denominator.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from statistics import median

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory, Verdict
from nightshift_core.label import IncidentKind, Label
from nightshift_evals.fault_catalogue import FAULTS
from nightshift_evals.runs import Outcome, Run, Usage


class ScoringError(Exception):
    """The runs don't cover the incidents exactly, so no score would be honest."""


class Metric(StrEnum):
    AC1 = "AC@1"
    AC3 = "AC@3"
    OVERALL = "Overall accuracy"
    FAULT_TYPE = "Fault type accuracy"
    EXACT = "Exact match"
    REACHABLE = "Path reachability"
    UNGROUNDED = "Ungrounded diagnosis rate"
    FALSE_ALARM = "False alarm rate"
    BRIER = "Brier score"


GROUPS = (
    "all",
    *(f"family: {item.value}" for item in FaultCategory if item != "other"),
    "types: seen",
    "types: held out",
    *(f"kind: {kind.value}" for kind in IncidentKind),
)


@dataclass(frozen=True)
class Incident:
    label: Label
    alert_service: ComponentId


@dataclass(frozen=True)
class ScoredRun:
    """`parts` has a value for each metric that this run counts in.

    `confidence` is None unless the run reported a fault with a real probability.
    """

    incident_id: str
    seed: int
    groups: frozenset[str]
    outcome: Outcome
    parts: dict[Metric, float]
    confidence: float | None
    usage: Usage


@dataclass(frozen=True)
class CurvePoint:
    confidence: float
    coverage: float
    risk: float


@dataclass(frozen=True)
class Quantiles:
    median: float
    p95: float
    measured: int


def score(
    incidents: Sequence[Incident],
    runs: Sequence[Run],
    *,
    confidence_is_probability: bool = True,
) -> list[ScoredRun]:
    """Score every run. Raises ScoringError if a run is missing or repeated."""
    by_id = {incident.label.incident_id: incident for incident in incidents}
    if len(by_id) != len(incidents):
        raise ScoringError("an incident is listed twice")
    seeds = {run.seed for run in runs}
    expected = {(incident_id, seed) for incident_id in by_id for seed in seeds}
    found = {(run.incident_id, run.seed) for run in runs}
    if found != expected or len(runs) != len(found):
        raise ScoringError("every incident needs each seed exactly once")
    return [
        _score_run(by_id[run.incident_id], run, confidence_is_probability)
        for run in runs
    ]


def groups_of(label: Label) -> frozenset[str]:
    faults = [FAULTS[fault.fault_id] for fault in label.faults]
    groups = {"all", f"kind: {label.kind.value}"}
    groups.update(f"family: {fault.family.value}" for fault in faults)
    if faults:
        held_out = any(fault.held_out for fault in faults)
        groups.add("types: held out" if held_out else "types: seen")
    return frozenset(groups)


def in_group(scored: Iterable[ScoredRun], group: str) -> list[ScoredRun]:
    return [run for run in scored if group in run.groups]


def total(scored: Iterable[ScoredRun], metric: Metric) -> tuple[float, int]:
    values = [run.parts[metric] for run in scored if metric in run.parts]
    return math.fsum(values), len(values)


def rate(scored: Iterable[ScoredRun], metric: Metric) -> float | None:
    """Return the metric, or None if there was nothing to measure."""
    value, count = total(scored, metric)
    return value / count if count else None


def risk_coverage(scored: Sequence[ScoredRun]) -> list[CurvePoint] | None:
    answered = [run for run in scored if run.confidence is not None]
    if not answered:
        return None
    curve = []
    for level in sorted({run.confidence or 0.0 for run in answered}, reverse=True):
        chosen = [run for run in answered if (run.confidence or 0.0) >= level]
        wrong = sum(1 - run.parts.get(Metric.AC1, 0.0) for run in chosen)
        curve.append(CurvePoint(level, len(chosen) / len(scored), wrong / len(chosen)))
    return curve


def quantiles(values: Iterable[float | None]) -> Quantiles | None:
    """Return the median and the nearest-rank 95th percentile."""
    known = sorted(value for value in values if value is not None)
    if not known:
        return None
    rank = math.ceil(len(known) * 95 / 100)
    return Quantiles(float(median(known)), known[rank - 1], len(known))


def _score_run(incident: Incident, run: Run, is_probability: bool) -> ScoredRun:
    outcome, diagnosis = run.read()
    parts: dict[Metric, float]
    if incident.label.faults:
        parts = _score_fault(incident, diagnosis)
    else:
        verdict = diagnosis.verdict if diagnosis else None
        parts = {
            Metric.OVERALL: float(verdict is Verdict.NO_FAULT),
            Metric.FALSE_ALARM: float(verdict is Verdict.FAULT),
        }
    confidence = None
    if is_probability and diagnosis and diagnosis.root_causes:
        confidence = diagnosis.root_causes[0].confidence
        parts[Metric.BRIER] = (confidence - parts.get(Metric.AC1, 0.0)) ** 2
    return ScoredRun(
        incident_id=run.incident_id,
        seed=run.seed,
        groups=groups_of(incident.label),
        outcome=outcome,
        parts=parts,
        confidence=confidence,
        usage=run.usage,
    )


def _score_fault(
    incident: Incident, diagnosis: Diagnosis | None
) -> dict[Metric, float]:
    causes = diagnosis.root_causes if diagnosis else ()
    labelled = {
        (fault.component_id, FAULTS[fault.fault_id].family)
        for fault in incident.label.faults
    }
    roots = {component for component, _ in labelled}
    named = [(cause.component_id, cause.fault_type) for cause in causes]
    correct = bool(named) and named[0][0] in roots
    parts = {
        Metric.AC1: float(correct),
        Metric.AC3: float(any(component in roots for component, _ in named[:3])),
        Metric.OVERALL: float(correct),
        Metric.EXACT: float(set(named) == labelled),
        Metric.REACHABLE: 0.0,
    }
    if diagnosis and correct:
        grounded = _has_valid_path(incident, diagnosis, named[0][0])
        parts[Metric.FAULT_TYPE] = float(named[0] in labelled)
        parts[Metric.REACHABLE] = float(grounded)
        parts[Metric.UNGROUNDED] = float(not grounded)
    return parts


def _has_valid_path(
    incident: Incident, diagnosis: Diagnosis, root: ComponentId
) -> bool:
    edges = {(edge.source, edge.target) for edge in diagnosis.propagation}
    return any(
        path[0] == root
        and path[-1] == incident.alert_service
        and all(step in edges for step in pairwise(path))
        for path in incident.label.paths
    )
