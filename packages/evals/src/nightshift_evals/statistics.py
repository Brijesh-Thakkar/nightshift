"""Intervals and comparisons that treat the incident as the unit (PRD section 8.5).

Runs of the same incident aren't independent, so every method here first groups the
runs by incident. The random numbers have a fixed seed, so a report can be repeated.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product

import numpy as np

from nightshift_evals.scoring import Metric, ScoredRun

RANDOM_SEED = 20261223
RESAMPLES = 10_000
CONFIDENCE = 0.95
MAX_EXACT = 14  # Up to 2 ** 14 sign patterns are listed, and more are sampled.


class StatisticsError(Exception):
    """The systems can't be compared on this metric."""


@dataclass(frozen=True)
class Interval:
    low: float
    high: float


@dataclass(frozen=True)
class Comparison:
    """`difference` is the first system minus the second, averaged over incidents."""

    difference: float
    p_value: float
    incidents: int


def bootstrap_interval(scored: Sequence[ScoredRun], metric: Metric) -> Interval | None:
    """Return the 95% percentile interval, or None if there is nothing to measure.

    Incidents are drawn with replacement, and all runs of an incident stay together.
    A draw with an empty denominator can't give a value, so it is left out.
    """
    sums = _by_incident(scored, metric)
    incidents = sorted({run.incident_id for run in scored})
    if not sums:
        return None
    parts = np.array([sums.get(incident, (0.0, 0)) for incident in incidents])
    random = np.random.default_rng(RANDOM_SEED)
    drawn = random.integers(len(parts), size=(RESAMPLES, len(parts)))
    totals = parts[drawn].sum(axis=1)
    totals = totals[totals[:, 1] > 0]
    tail = (1 - CONFIDENCE) / 2
    low, high = np.quantile(totals[:, 0] / totals[:, 1], [tail, 1 - tail])
    return Interval(float(low), float(high))


def paired_permutation_test(
    first: Sequence[ScoredRun], second: Sequence[ScoredRun], metric: Metric
) -> Comparison:
    """Compare two systems on the same incidents, with a two-sided test.

    If the systems were equal, each incident's difference could as well have the
    other sign. The p-value is the share of sign patterns that give a difference at
    least as large. Seeds are averaged within each incident first.
    """
    a, b = _by_incident(first, metric), _by_incident(second, metric)
    if not a or set(a) != set(b):
        raise StatisticsError("both systems need a value for the same incidents")
    differences = np.array([a[i][0] / a[i][1] - b[i][0] / b[i][1] for i in sorted(a)])
    changed = differences[differences != 0]
    observed = abs(changed.sum())
    if len(changed) <= MAX_EXACT:
        signs = np.array(list(product((1, -1), repeat=len(changed))))
        extreme = np.abs(signs @ changed) >= observed - 1e-9
        p_value = float(extreme.mean()) if len(changed) else 1.0
    else:
        random = np.random.default_rng(RANDOM_SEED)
        signs = random.choice((1, -1), size=(RESAMPLES, len(changed)))
        extreme = np.abs(signs @ changed) >= observed - 1e-9
        # The observed pattern counts too, so p can never be 0.
        p_value = float((extreme.sum() + 1) / (RESAMPLES + 1))
    return Comparison(float(differences.mean()), p_value, len(differences))


def holm(p_values: Sequence[float]) -> list[float]:
    """Correct p-values for several comparisons (Holm, 1979)."""
    adjusted = [0.0] * len(p_values)
    highest = 0.0
    order = sorted(range(len(p_values)), key=lambda index: p_values[index])
    for position, index in enumerate(order):
        highest = max(highest, min(1.0, p_values[index] * (len(p_values) - position)))
        adjusted[index] = highest
    return adjusted


def _by_incident(
    scored: Sequence[ScoredRun], metric: Metric
) -> dict[str, tuple[float, int]]:
    """Return each incident's sum and number of runs, if the metric has any there."""
    values: dict[str, list[float]] = defaultdict(list)
    for run in scored:
        if metric in run.parts:
            values[run.incident_id].append(run.parts[metric])
    return {incident: (sum(parts), len(parts)) for incident, parts in values.items()}
