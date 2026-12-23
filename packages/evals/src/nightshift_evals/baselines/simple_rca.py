"""B1, SimpleRCA: the service with the most threshold alerts.

From "Rethinking the Evaluation of Microservice RCA", section 3.1.2,
https://arxiv.org/abs/2510.04711. The paper describes three kinds of alert:

- Metrics: the current value is above a threshold from historical data, "such as the
  3-sigma rule or the 95th percentile".
- Traces: a service's P95 latency is a multiple of its normal value, "e.g., 3x".
- Logs: the number of entries with an error keyword is above a "predefined threshold".

The paper gives no exact values, no windows and no way to break ties. These are our
choices. They were set before any incident existed, and may only be changed on dev:

- Normal is everything before the estimated onset (see nightshift_telemetry/onset.py).
- A metric's current value is its last sample at or before the alert, at most 60 s
  old. The threshold is mean + 3 standard deviations. Each series gives at most one
  alert, and only a rise counts, as in the paper.
- The latency multiple is 3. Both windows need at least 5 spans.
- Logs need 10 entries between the onset and the alert. An entry counts if its
  severity or template ID has a keyword, because a bundle holds no message text.
- All alerts have the same weight. Without any alert the answer is "no_fault".
"""

from collections import Counter

import numpy as np

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, Verdict
from nightshift_evals.baselines.ranking import to_diagnosis
from nightshift_telemetry.backend import MetricSeries
from nightshift_telemetry.bundle import Bundle
from nightshift_telemetry.onset import (
    MIN_NORMAL,
    Onset,
    estimate_onset,
    values_between,
)

SIGMAS = 3
MAX_AGE_SECONDS = 60
LATENCY_MULTIPLE = 3
MIN_SPANS = 5
MIN_ERROR_LOGS = 10
KEYWORDS = ("ERROR", "FAIL", "EXCEPTION")


def diagnose(bundle: Bundle) -> Diagnosis:
    onset = estimate_onset(bundle)
    series = bundle.metric_series()
    alerts = Counter(s.service for s in series if _metric_alert(bundle, s, onset))
    alerts.update(_slow_services(bundle, onset))
    alerts.update(_failing_services(bundle, onset))
    count = alerts.total()
    return to_diagnosis(
        alerts,
        {name: f"Raised {n} of {count} alerts." for name, n in alerts.items()},
        onset,
        when_empty=Verdict.NO_FAULT if series else Verdict.INSUFFICIENT_EVIDENCE,
    )


def _metric_alert(bundle: Bundle, series: MetricSeries, onset: Onset) -> bool:
    start = bundle.manifest.window.start.timestamp()
    alert = bundle.alert.fired_at.timestamp()
    normal = values_between(series, start, onset.time)
    current = values_between(series, alert - MAX_AGE_SECONDS, alert + 1e-6)
    if len(normal) < MIN_NORMAL or not current:
        return False
    threshold = float(np.mean(normal) + SIGMAS * np.std(normal))
    # A constant metric has a threshold equal to its value, give or take rounding.
    return current[-1] > threshold + 1e-9 * abs(threshold)


def _slow_services(bundle: Bundle, onset: Onset) -> list[ComponentId]:
    alert = bundle.alert.fired_at.timestamp()
    before: dict[ComponentId, list[float]] = {}
    during: dict[ComponentId, list[float]] = {}
    for span in bundle.spans():
        if span.start <= alert:
            window = before if span.start < onset.time else during
            window.setdefault(span.service, []).append(span.duration_ms)
    return [
        service
        for service, durations in during.items()
        if min(len(durations), len(before.get(service, ()))) >= MIN_SPANS
        and np.percentile(durations, 95)
        > LATENCY_MULTIPLE * np.percentile(before[service], 95)
    ]


def _failing_services(bundle: Bundle, onset: Onset) -> list[ComponentId]:
    alert = bundle.alert.fired_at.timestamp()
    errors = Counter(
        log.service
        for log in bundle.logs()
        if onset.time <= log.time <= alert
        and any(
            word in f"{log.severity} {log.template_id}".upper() for word in KEYWORDS
        )
    )
    return [service for service, count in errors.items() if count >= MIN_ERROR_LOGS]
