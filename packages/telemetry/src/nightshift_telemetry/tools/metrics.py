"""query_metric and compare_services."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import Field

from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.onset import ABNORMAL_IQRS, Normal, learn_normal
from nightshift_telemetry.ranking import MAX_SCORE
from nightshift_telemetry.safe import SafeSeries
from nightshift_telemetry.tools.incident import (
    ArgumentError,
    Incident,
    clock,
    names,
    stamp,
    tidy,
)

BUCKETS = 20
MAX_MISSING = 0.25  # Above this share of missing samples, "normal" isn't claimed.
MAX_VALUE = 1e300  # Larger values, infinity and NaN count as missing.
MIN_ABNORMAL = 2  # One odd sample is noise. The onset rule wants two as well.
_LEVELS = "0 is the lowest value and 9 the highest. A dot means no sample."

type MetricName = Annotated[str, Field(min_length=1, max_length=64)]


class Aggregate(StrEnum):
    """How series with different labels are combined at each moment."""

    AVG = "avg"
    MAX = "max"
    MIN = "min"
    SUM = "sum"


class QueryMetric(StrictModel):
    service: ComponentId
    metric: MetricName
    window: Window
    agg: Aggregate


class CompareServices(StrictModel):
    metric: MetricName
    window: Window


@dataclass(frozen=True)
class Summary:
    """One metric of one component, compared with the time before the onset."""

    status: Status
    finding: str
    facts: dict[str, object]
    change: float = 0.0  # The largest distance from normal, in IQRs.


def check_metric(incident: Incident, metric: str) -> None:
    if metric not in incident.metrics:
        valid = ", ".join(incident.metrics) or "none, no metric was recorded"
        raise ArgumentError(f"metric: not recorded here. Valid: {valid}"[:1200])


def query_metric(incident: Incident, arguments: QueryMetric) -> Answer:
    service = incident.check_service(arguments.service)
    start, end = incident.check_window(arguments.window)
    check_metric(incident, arguments.metric)
    series = _of(incident, service, arguments.metric)
    whole = summarize(incident, series, start, end, arguments.agg)
    facts = dict(whole.facts)
    if not series:
        facts["reported_by"] = names(incident.metrics[arguments.metric])
    rows: list[tuple[float, Row]] = []
    if len(series) > 1:
        for one in series:
            part = summarize(incident, [one], start, end, arguments.agg)
            kept = ("baseline_median", "window_median", "window_max")
            row = {name: part.facts.get(name) for name in kept}
            rows.append(
                (part.change, {"labels": one.labels, "status": part.status, **row})
            )
    rows.sort(key=lambda item: -item[0])
    return Answer(whole.status, whole.finding, facts, [row for _, row in rows])


def compare_services(incident: Incident, arguments: CompareServices) -> Answer:
    start, end = incident.check_window(arguments.window)
    check_metric(incident, arguments.metric)
    found = [
        (
            service,
            summarize(
                incident,
                _of(incident, service, arguments.metric),
                start,
                end,
                Aggregate.AVG,
            ),
        )
        for service in incident.metrics[arguments.metric]
    ]
    found.sort(key=lambda item: -item[1].change)
    kept = ("change_iqrs", "baseline_median", "window_median", "first_abnormal")
    rows = [
        {
            "service": service,
            "status": summary.status,
            **{name: summary.facts[name] for name in kept if name in summary.facts},
        }
        for service, summary in found
    ]
    silent = [c for c in incident.components if c not in dict(found)]
    status = worst([summary.status for _, summary in found])
    counts = Counter(summary.status for _, summary in found)
    return Answer(
        status,
        f"{counts[Status.ANOMALY]} of {len(found)} components with this metric were"
        f" abnormal, and {counts[Status.NO_DATA]} had no data in this window.",
        {"never_reported_by": names(silent)},
        rows,
    )


def worst(statuses: Sequence[Status]) -> Status:
    """Combine parts. Missing data in one part means that "normal" isn't certain."""
    if Status.ANOMALY in statuses:
        return Status.ANOMALY
    if all(status is Status.NO_DATA for status in statuses):
        return Status.NO_DATA
    if set(statuses) == {Status.NO_ANOMALY}:
        return Status.NO_ANOMALY
    return Status.INCONCLUSIVE


def summarize(
    incident: Incident,
    series: Sequence[SafeSeries],
    start: float,
    end: float,
    agg: Aggregate,
) -> Summary:
    samples = _combine(series, agg)
    inside = [(time, value) for time, value in samples if start <= time <= end]
    if not inside:
        return _nothing(samples, start)
    onset = incident.onset.time
    normal = learn_normal([value for time, value in samples if time < onset])
    values = [value for _, value in inside]
    missing = _missing(samples, start, end, len(inside))
    facts: dict[str, object] = {
        "samples": len(inside),
        "missing_samples": missing,
        "window_median": tidy(_median(values)),
        "window_min": tidy(min(values)),
        "window_max": tidy(max(values)),
        "last_value": tidy(values[-1]),
        "sparkline": sparkline(inside, start, end),
        "sparkline_scale": _LEVELS,
    }
    if normal is None:
        return Summary(
            Status.INCONCLUSIVE,
            "There are too few samples from before the estimated onset to say what"
            " is normal.",
            facts,
        )
    change = min(MAX_SCORE, max(normal.deviation(value) for value in values))
    facts |= {
        "baseline_median": tidy(normal.median),
        "baseline_iqr": tidy(normal.iqr),
        "change_iqrs": tidy(change),
    }
    first = _first_abnormal(inside, normal)
    if first is not None:
        facts["first_abnormal"] = clock(first)
        return Summary(
            Status.ANOMALY,
            f"The metric left its normal range (more than {ABNORMAL_IQRS} IQRs from"
            " the median).",
            facts,
            change,
        )
    if missing > MAX_MISSING * (missing + len(inside)):
        return Summary(
            Status.INCONCLUSIVE,
            "The recorded samples look normal, but many are missing. Missing"
            " telemetry is itself a finding.",
            facts,
            change,
        )
    return Summary(
        Status.NO_ANOMALY, "The metric stayed in its normal range.", facts, change
    )


def sparkline(samples: Sequence[tuple[float, float]], start: float, end: float) -> str:
    """Draw the averages of 20 equal parts of the window as digits."""
    buckets: list[list[float]] = [[] for _ in range(BUCKETS)]
    width = (end - start) / BUCKETS
    for time, value in samples:
        buckets[min(BUCKETS - 1, int((time - start) / width))].append(value)
    # Dividing first keeps the sum of very large values finite.
    means = [sum(v / len(b) for v in b) if b else None for b in buckets]
    known = [mean for mean in means if mean is not None]
    low, high = min(known), max(known)
    spread = high / 2 - low / 2
    return "".join(
        "."
        if mean is None
        else str(round(9 * ((mean / 2 - low / 2) / spread)) if spread else 0)
        for mean in means
    )


def _of(incident: Incident, service: ComponentId, metric: str) -> list[SafeSeries]:
    return [
        series
        for series in incident.telemetry.metric_series()
        if series.service is service and series.metric == metric
    ]


def _combine(series: Sequence[SafeSeries], agg: Aggregate) -> list[tuple[float, float]]:
    moments: dict[float, list[float]] = defaultdict(list)
    for one in series:
        for time, value in zip(one.times, one.values, strict=True):
            if value is not None and abs(value) < MAX_VALUE:
                moments[time].append(value)
    return [(time, _apply(agg, moments[time])) for time in sorted(moments)]


def _apply(agg: Aggregate, values: Sequence[float]) -> float:
    match agg:
        case Aggregate.AVG:
            return sum(value / len(values) for value in values)
        case Aggregate.MAX:
            return max(values)
        case Aggregate.MIN:
            return min(values)
        case Aggregate.SUM:
            return min(MAX_VALUE, max(-MAX_VALUE, sum(values)))


def _nothing(samples: Sequence[tuple[float, float]], start: float) -> Summary:
    earlier = [time for time, _ in samples if time < start]
    facts: dict[str, object] = {"samples": 0}
    if not samples:
        text = "This component never reported this metric."
    else:
        text = "This metric has samples at other times, but none in this window."
        if earlier:
            facts["last_sample_before"] = stamp(earlier[-1])
    return Summary(
        Status.NO_DATA, f"{text} Missing telemetry is itself a finding.", facts
    )


def _missing(
    samples: Sequence[tuple[float, float]], start: float, end: float, found: int
) -> int:
    """Estimate how many samples the window lacks, from the usual time between two."""
    times = [time for time, _ in samples]
    gaps = sorted(b - a for a, b in zip(times, times[1:], strict=False))
    if not gaps:
        return 0
    return max(0, int((end - start) / gaps[len(gaps) // 2]) - found)


def _first_abnormal(
    samples: Sequence[tuple[float, float]], normal: Normal
) -> float | None:
    """Return the start of the first run of abnormal samples that is long enough."""
    run: list[float] = []
    for time, value in samples:
        run = [*run, time] if normal.is_abnormal(value) else []
        if len(run) == MIN_ABNORMAL:
            return run[0]
    return None


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return ordered[middle - 1] / 2 + ordered[middle] / 2
