"""B2, RobustScorer from BARO: how far each metric moved from its normal median.

From "BARO: Robust Root Cause Analysis for Microservices", section 3.4,
https://arxiv.org/abs/2405.09330. The median and IQR of each metric are learned from
the data before the anomaly. Its score is the largest |x - median| / IQR after that
(equations 3 and 4). Services follow from the ranking of their metrics. The scoring is
in nightshift_telemetry/ranking.py, because the agent gets the same ranking as a hint.

Differences from the paper:

- The paper finds the start of the anomaly with Bayesian change point detection.
  Here it comes from the simpler rule in nightshift_telemetry/onset.py.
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

from nightshift_core.diagnosis import Diagnosis, Verdict
from nightshift_evals.baselines.ranking import to_diagnosis
from nightshift_telemetry.bundle import Bundle
from nightshift_telemetry.onset import estimate_onset
from nightshift_telemetry.ranking import robust_scores


def diagnose(bundle: Bundle) -> Diagnosis:
    onset = estimate_onset(bundle)
    result = robust_scores(bundle, onset)
    notes = []
    if result.constant:
        notes.append(
            f"{result.constant} series have an IQR of 0 and were scored with 1."
        )
    if result.skipped:
        notes.append(
            f"{result.skipped} series have too little data and were not scored."
        )
    return to_diagnosis(
        result.scores,
        {
            service: f"RobustScorer score {score:.4g}, its best metric."
            for service, score in result.scores.items()
        },
        onset,
        when_empty=Verdict.INSUFFICIENT_EVIDENCE,
        notes=notes,
    )
