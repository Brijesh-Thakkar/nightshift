"""The impact gate (LAB-12), the alert, and whether the shop is well again.

A number counts only if it held for 60 seconds. So the drop of an objective is the
largest one that every sample of some whole minute reached.
"""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from nightshift_core.alert import Alert, Objective
from nightshift_core.components import ComponentId
from nightshift_core.label import Impact
from nightshift_recorder.export import RecordError, Source, series
from nightshift_recorder.metrics import STEP_S

HOLD_S = 60
MIN_DROP_POINTS = 2.0
FINE_P95_MS = 250
MIN_P95_RATIO = 2.0
CURRENT = "objective:current:rate1m"
FIRING = 'ALERTS{alertstate="firing"}'
ALERT_STEP_S = 5

type Samples = Sequence[tuple[float, float]]


@dataclass(frozen=True)
class Target:
    """An entry of lab/deploy/objectives.yaml."""

    service: ComponentId
    target: float
    summary: str


@dataclass(frozen=True)
class Fired:
    objective: Objective
    at: float


def held(samples: Samples, seconds: float = HOLD_S) -> float:
    """Return the highest value that a whole minute never fell below, or 0."""
    best = 0.0
    run: list[tuple[float, float]] = []
    for time, value in samples:
        if run and time - run[-1][0] > 1.5 * STEP_S:
            run = []  # A gap says nothing, so the minute starts again.
        run.append((time, value))
        while len(run) > 1 and time - run[1][0] >= seconds:
            run.pop(0)
        if time - run[0][0] >= seconds:
            best = max(best, min(value for _, value in run))
    return best


def objective(prometheus: Source, name: Objective, start: float, end: float) -> Samples:
    query = f'{CURRENT}{{objective="{name.value}"}}'
    found = series(prometheus, query, start, end)
    return found[0][1] if found else []


def drop(normal: Samples, later: Samples) -> float:
    if not normal:
        raise RecordError("an objective has no normal value")
    level = statistics.median(value for _, value in normal)
    return round(held([(time, level - value) for time, value in later]), 2)


def growth(normal: Samples, later: Samples) -> float:
    if not normal:
        raise RecordError("an objective has no normal value")
    level = max(1.0, statistics.median(value for _, value in normal))
    return round(held([(time, value / level) for time, value in later]), 2)


def measure(prometheus: Source, start: float, onset: float, end: float) -> Impact:
    def both(name: Objective) -> tuple[Samples, Samples]:
        # The current value looks back one minute, so the first minute has none.
        normal = objective(prometheus, name, start, onset)
        return normal, objective(prometheus, name, onset, end)

    return Impact(
        success_drop_points=drop(*both(Objective.CHECKOUT_SUCCESS)),
        p95_ratio=growth(*both(Objective.GATEWAY_P95_LATENCY)),
        notification_drop_points=drop(*both(Objective.ORDER_NOTIFICATION)),
    )


def is_enough(impact: Impact) -> bool:
    return (
        impact.success_drop_points >= MIN_DROP_POINTS
        or impact.p95_ratio >= MIN_P95_RATIO
        or impact.notification_drop_points >= MIN_DROP_POINTS
    )


def fired_alerts(prometheus: Source, start: float, end: float) -> list[Fired]:
    """Return when each objective's alert first fired, in order."""
    first: dict[Objective, float] = {}
    for labels, samples in series(prometheus, FIRING, start, end, ALERT_STEP_S):
        if samples:
            name = Objective(labels["objective"])
            first[name] = min(samples[0][0], first.get(name, samples[0][0]))
    return sorted((Fired(*item) for item in first.items()), key=lambda f: f.at)


def make_alert(
    prometheus: Source,
    incident_id: str,
    fired: Fired,
    targets: Mapping[Objective, Target],
) -> Alert:
    """Describe the alert that really fired, with the value at that moment."""
    samples = objective(prometheus, fired.objective, fired.at - 60, fired.at)
    if not samples:
        raise RecordError("the alert's objective has no value")
    target = targets[fired.objective]
    return Alert(
        schema_version="1.0",
        incident_id=incident_id,
        objective=fired.objective,
        service=target.service,
        fired_at=datetime.fromtimestamp(fired.at, UTC),
        observed=round(samples[-1][1], 2),
        target=target.target,
        summary=target.summary,
    )


def is_well(prometheus: Source, start: float, onset: float, now: float) -> bool:
    """Whether the last whole minute was nearly as good as the normal time.

    Every sample of checkout success has to be good. The other two jump around: orders
    and notifications are counted by two services, and there is only about one a second,
    so one sample can miss what the next one has. For them the minute's middle counts.
    """
    for name in Objective:
        normal = objective(prometheus, name, start, onset)
        later = objective(prometheus, name, now - HOLD_S, now)
        if not normal or len(later) < HOLD_S // STEP_S:
            return False
        level = statistics.median(value for _, value in normal)
        values = [value for _, value in later]
        middle = statistics.median(values)
        match name:
            case Objective.CHECKOUT_SUCCESS:
                good = level - min(values) < MIN_DROP_POINTS
            case Objective.ORDER_NOTIFICATION:
                good = level - middle < MIN_DROP_POINTS
            case Objective.GATEWAY_P95_LATENCY:
                # Rare searches are slow for a while after an empty cache. Below half of
                # the objective nobody would call that a problem.
                good = middle < max(MIN_P95_RATIO * level, FINE_P95_MS)
        if not good:
            return False
    return True
