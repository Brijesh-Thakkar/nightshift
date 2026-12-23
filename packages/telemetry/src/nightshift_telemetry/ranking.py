"""RobustScorer from BARO: how far each metric moved from its normal median.

From "BARO: Robust Root Cause Analysis for Microservices", section 3.4,
https://arxiv.org/abs/2405.09330. The median and IQR of each metric are learned from
the data before the anomaly. Its score is the largest |x - median| / IQR after that
(equations 3 and 4). Services follow from the ranking of their metrics.

Baseline B2 uses this as an answer, and the triage step (PRD section 6.1) as a hint.
nightshift_evals/baselines/robust_scorer.py lists the differences from the paper.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from nightshift_core.components import ComponentId
from nightshift_telemetry.onset import (
    MetricSource,
    Onset,
    learn_normal,
    values_between,
)

MAX_SCORE = 1e12  # Keeps the sum of all scores finite.


@dataclass(frozen=True)
class RobustScores:
    """`constant` series have an IQR of 0. `skipped` ones have too little data."""

    scores: Mapping[ComponentId, float]
    constant: int
    skipped: int


def rank_scores(
    scores: Mapping[ComponentId, float],
) -> list[tuple[ComponentId, float]]:
    """List components by score. Ties follow the component list."""
    order = list(ComponentId)
    return sorted(
        ((component, score) for component, score in scores.items() if score > 0),
        key=lambda item: (-item[1], order.index(item[0])),
    )


def robust_scores(source: MetricSource, onset: Onset) -> RobustScores:
    window = source.window
    scores: dict[ComponentId, float] = {}
    constant = skipped = 0
    for series in source.metric_series():
        before = values_between(series, window.start.timestamp(), onset.time)
        after = values_between(series, onset.time, window.end.timestamp() + 1e-6)
        normal = learn_normal(before)
        if normal is None or not after:
            skipped += 1
            continue
        constant += normal.iqr == 0
        score = min(MAX_SCORE, max(normal.deviation(value) for value in after))
        if score > scores.get(series.service, 0.0):
            scores[series.service] = score
    return RobustScores(scores, constant, skipped)
