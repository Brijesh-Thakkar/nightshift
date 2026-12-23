"""Estimate when the problem began, from the alert time and the telemetry only.

BARO [6] uses Bayesian change point detection for this, over the latency and error
metrics of all services (https://arxiv.org/abs/2405.09330, sections 3.1 and 3.3).
This is a simpler rule. The triage step (PRD section 6.1) and both baselines share it:

1. The first three minutes of the recording count as normal. LAB-10 promises five.
2. For each metric of the alerting service, start at the alert and walk back while
   the values are more than 3 IQRs from the normal median.
3. The earliest start of such a stretch is the onset. It needs two samples or more.

Walking back from the alert skips an earlier disturbance that healed itself. If no
stretch is found, the onset is one minute before the alert, and the answer says so.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import numpy as np

from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window

REFERENCE_SECONDS = 180
FALLBACK_SECONDS = 60
ABNORMAL_IQRS = 3
MIN_NORMAL = 4  # The same minimum as in BARO's own code.


class Samples(Protocol):
    """One metric of one service, raw or sanitized."""

    @property
    def service(self) -> ComponentId: ...

    @property
    def times(self) -> Sequence[float]: ...

    @property
    def values(self) -> Sequence[float | None]: ...


class FiredAlert(Protocol):
    @property
    def service(self) -> ComponentId: ...

    @property
    def fired_at(self) -> datetime: ...


class MetricSource(Protocol):
    """The baselines pass a raw bundle, and the triage step sanitized telemetry."""

    @property
    def alert(self) -> FiredAlert: ...

    @property
    def window(self) -> Window: ...

    def metric_series(self) -> Sequence[Samples]: ...


@dataclass(frozen=True)
class Onset:
    time: float
    found: bool


@dataclass(frozen=True)
class Normal:
    """The median and interquartile range of a metric's normal values."""

    median: float
    iqr: float

    def deviation(self, value: float) -> float:
        """Return the distance from the median in IQRs.

        With an IQR of 0 the scale is 1, as in BARO's own code.
        """
        return abs(value - self.median) / (self.iqr or 1.0)

    def is_abnormal(self, value: float) -> bool:
        if self.iqr == 0:  # The metric never moved, so any change is unusual.
            return not math.isclose(value, self.median, rel_tol=1e-9, abs_tol=1e-12)
        return self.deviation(value) > ABNORMAL_IQRS


def values_between(series: Samples, start: float, end: float) -> list[float]:
    """Return the values that were recorded in [start, end). NaN counts as missing."""
    return [value for time, value in _recorded(series) if start <= time < end]


def learn_normal(values: Sequence[float]) -> Normal | None:
    """Return None if there are too few values to say what is normal."""
    if len(values) < MIN_NORMAL:
        return None
    low, median, high = (float(q) for q in np.percentile(values, [25, 50, 75]))
    iqr = high - low
    # Rounding can leave a tiny IQR where the values are really constant.
    return Normal(median, 0.0 if iqr <= 1e-12 * max(1.0, abs(median)) else iqr)


def estimate_onset(source: MetricSource) -> Onset:
    start = source.window.start.timestamp()
    alert = source.alert.fired_at.timestamp()
    starts = [
        _start_of_stretch(series, start, alert)
        for series in source.metric_series()
        if series.service is source.alert.service
    ]
    found = [time for time in starts if time is not None]
    if found:
        return Onset(min(found), True)
    return Onset(max(start, alert - FALLBACK_SECONDS), False)


def _start_of_stretch(series: Samples, start: float, alert: float) -> float | None:
    reference_end = start + REFERENCE_SECONDS
    normal = learn_normal(values_between(series, start, reference_end))
    if normal is None:
        return None
    stretch: list[float] = []
    for time, value in reversed(_recorded(series)):
        if time > alert:
            continue
        if time < reference_end or not normal.is_abnormal(value):
            break
        stretch.append(time)
    return stretch[-1] if len(stretch) >= 2 else None


def _recorded(series: Samples) -> list[tuple[float, float]]:
    pairs = zip(series.times, series.values, strict=True)
    return [(t, v) for t, v in pairs if v is not None and math.isfinite(v)]
