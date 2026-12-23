"""B2, RobustScorer from BARO: how far each metric moved from its normal median.

From "BARO: Robust Root Cause Analysis for Microservices", section 3.4,
https://arxiv.org/abs/2405.09330. The median and IQR of each metric are learned from
the data before the anomaly. Its score is the largest |x - median| / IQR after that
(equations 3 and 4). Services follow from the ranking of their metrics.

Differences from the paper:

- The paper finds the start of the anomaly with Bayesian change point detection.
  Here it comes from the simpler rule in onset.py.
- The paper doesn't say how to turn metrics into services. Here a service has the
  score of its best metric, which gives the order of first appearance.
- The paper doesn't discuss an IQR of 0. Its published code divides by 1 instead, and
  so does this. Such a score depends on the metric's unit, so the answer says how
  many series are affected.
- The paper doesn't discuss missing data. Its code skips a metric with fewer than 4
  normal values or none afterwards. This does too, and the answer says how many. A
  service without any usable metric can't be ranked.
- Quartiles are interpolated. The paper's code takes the nearest value.

This baseline always blames something, so it can't recognise a no-fault incident.
"""

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, Verdict
from nightshift_evals.baselines.onset import (
    estimate_onset,
    learn_normal,
    values_between,
)
from nightshift_evals.baselines.ranking import to_diagnosis
from nightshift_telemetry.bundle import Bundle

MAX_SCORE = 1e12  # Keeps the sum of all scores finite.


def diagnose(bundle: Bundle) -> Diagnosis:
    onset = estimate_onset(bundle)
    window = bundle.manifest.window
    scores: dict[ComponentId, float] = {}
    reasons: dict[ComponentId, str] = {}
    constant = skipped = 0
    for series in bundle.metric_series():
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
            reasons[series.service] = (
                f"RobustScorer score {score:.4g}, its best metric."
            )
    notes = []
    if constant:
        notes.append(f"{constant} series have an IQR of 0 and were scored with 1.")
    if skipped:
        notes.append(f"{skipped} series have too little data and were not scored.")
    return to_diagnosis(
        scores,
        reasons,
        onset,
        when_empty=Verdict.INSUFFICIENT_EVIDENCE,
        notes=notes,
    )
