"""Which components were abnormal, and since when. The verifier reads it (PRD 6.1).

OpenRCA 2.0 (https://arxiv.org/abs/2606.27154) found that a right service can hide a
wrong story, so each step of a causal path is compared with what was measured. "Normal"
means the time before the estimated onset, and "abnormal" the rule that the tools use:
more than 3 IQRs from the median, twice in a row. A disturbance that was over before
the onset is left out, because the onset rule leaves it out too.

A component can fail without a metric of its own, so failed and slow calls, error logs,
pod trouble and silence count as well.
"""

from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence

from nightshift_core.components import ComponentId
from nightshift_telemetry.onset import REFERENCE_SECONDS, Normal, learn_normal
from nightshift_telemetry.safe import SafeLog, SafeSpan
from nightshift_telemetry.schema import SCHEMA
from nightshift_telemetry.tools.incident import Incident
from nightshift_telemetry.tools.metrics import MAX_VALUE
from nightshift_telemetry.tools.resources import NORMAL_REASONS
from nightshift_telemetry.triage import Abnormal, GraphEdge, Observed, Signal, triage

DEFAULT_INTERVAL = 15.0  # Seconds, if there are too few samples to tell.
SILENT_INTERVALS = 4  # A metric that misses this many samples in a row went silent.
MIN_RUN = 2  # The same minimum as in the tools and the onset rule.
MIN_FAILED = 0.05  # A smaller share of failed calls is noise.
SLOWER = 1.5  # Calls that got slower by less than this don't count.
ERRORS = frozenset({"error", "critical", "fatal"})
DATABASE = "database"  # What the shop's logs call Postgres.

type Samples = Sequence[tuple[float, float]]
type Judge = Callable[[float, Normal], bool]


def observe(incident: Incident) -> Observed:
    telemetry, onset = incident.telemetry, incident.onset
    interval = _interval(incident)
    found = [
        *_metrics(incident, interval),
        *_silence(incident, interval),
        *_calls(incident, interval),
        *_logs(incident, interval),
        *_pods(incident, interval),
    ]
    first: dict[tuple[ComponentId, Signal], float] = {}
    for item in found:
        key = (item.component, item.signal)
        first[key] = min(item.since, first.get(key, item.since))
    edges: tuple[GraphEdge, ...] = triage(telemetry).edges
    return Observed(
        alert_service=telemetry.alert.service,
        fired_at=telemetry.alert.fired_at.timestamp(),
        start=incident.start,
        end=incident.end,
        onset=onset.time,
        interval=interval,
        edges=edges,
        abnormal=tuple(
            Abnormal(component=component, signal=signal, since=first[component, signal])
            for component, signal in sorted(first)
        ),
    )


def _interval(incident: Incident) -> float:
    """The usual time between two samples of a metric."""
    gaps = sorted(
        later - earlier
        for series in incident.telemetry.metric_series()
        for earlier, later in zip(series.times, series.times[1:], strict=False)
        if later > earlier
    )
    return gaps[len(gaps) // 2] if gaps else DEFAULT_INTERVAL


def _abnormal(value: float, normal: Normal) -> bool:
    return normal.is_abnormal(value)


def _run_start(
    incident: Incident, interval: float, samples: Samples, judge: Judge = _abnormal
) -> float | None:
    """Return the start of the first abnormal run that reached the onset."""
    onset = incident.onset.time
    normal = learn_normal([value for time, value in samples if time < onset])
    if normal is None:
        return None
    run: list[float] = []
    for time, value in [*samples, (incident.end, None)]:
        if value is not None and judge(value, normal):
            run.append(time)
            continue
        if len(run) >= MIN_RUN and run[-1] >= onset - interval:
            return run[0]
        run = []
    return None


def _metrics(incident: Incident, interval: float) -> Iterator[Abnormal]:
    for series in incident.telemetry.metric_series():
        samples = [
            (time, value)
            for time, value in zip(series.times, series.values, strict=True)
            if value is not None and abs(value) < MAX_VALUE
        ]
        since = _run_start(incident, interval, samples)
        if since is not None:
            yield Abnormal(component=series.service, signal=Signal.METRIC, since=since)


def _silence(incident: Incident, interval: float) -> Iterator[Abnormal]:
    """A service whose metrics all stop, also if they come back later."""
    times: dict[ComponentId, set[float]] = defaultdict(set)
    for series in incident.telemetry.metric_series():
        pairs = zip(series.times, series.values, strict=True)
        times[series.service].update(time for time, value in pairs if value is not None)
    for service, found in times.items():
        moments = [*sorted(found), incident.end + interval]
        for earlier, later in zip(moments, moments[1:], strict=False):
            long = later - earlier > SILENT_INTERVALS * interval
            if long and later > incident.onset.time:
                since = earlier + interval
                yield Abnormal(component=service, signal=Signal.SILENCE, since=since)
                break


def _calls_to(incident: Incident) -> dict[ComponentId, list[SafeSpan]]:
    """Group calls by who was called. A command's span belongs to its store."""
    spans = incident.telemetry.spans
    owners = {(span.trace_id, span.span_id): span.service for span in spans}
    found: dict[ComponentId, list[SafeSpan]] = defaultdict(list)
    for span in spans:
        store = SCHEMA.store_of(span.operation)
        parent = span.parent_id and owners.get((span.trace_id, span.parent_id))
        if store is not None:
            found[store].append(span)
        elif parent is not span.service:
            found[span.service].append(span)
    return found


def _calls(incident: Incident, interval: float) -> Iterator[Abnormal]:
    width = 2 * interval
    for component, spans in _calls_to(incident).items():
        buckets: dict[int, list[SafeSpan]] = defaultdict(list)
        for span in spans:
            buckets[int((span.time - incident.start) // width)].append(span)
        failed: list[tuple[float, float]] = []
        slow: list[tuple[float, float]] = []
        for _, inside in sorted(buckets.items()):
            start = inside[0].time
            failed.append((start, sum(map(_failed, inside)) / len(inside)))
            durations = sorted(span.duration_ms for span in inside)
            slow.append((start, durations[len(durations) // 2]))

        def much(share: float, normal: Normal) -> bool:
            return share >= MIN_FAILED and normal.is_abnormal(share)

        def slower(duration: float, normal: Normal) -> bool:
            return duration > SLOWER * normal.median and normal.is_abnormal(duration)

        begun = _run_start(incident, interval, failed, much)
        if begun is not None:
            since = next(s.time for s in spans if s.time >= begun and _failed(s))
            yield Abnormal(component=component, signal=Signal.FAILED_CALLS, since=since)
        begun = _run_start(incident, interval, slow, slower)
        if begun is not None:
            usual = dict(slow)[begun] / SLOWER
            since = next(
                s.time for s in spans if s.time >= begun and s.duration_ms > usual
            )
            yield Abnormal(component=component, signal=Signal.SLOW_CALLS, since=since)


def _failed(span: SafeSpan) -> bool:
    return span.status == "error"


def _logs(incident: Incident, interval: float) -> Iterator[Abnormal]:
    """Errors of a service, and errors of others that name it as the dependency."""
    errors: dict[ComponentId, list[SafeLog]] = defaultdict(list)
    for log in incident.telemetry.logs:
        if log.severity.lower() not in ERRORS:
            continue
        errors[log.service].append(log)
        named = log.fields.get("dependency", "")
        other = ComponentId.POSTGRES if named == DATABASE else SCHEMA.service_of(named)
        if other is not None and other is not log.service:
            errors[other].append(log)
    width = 2 * interval
    count = int((incident.end - incident.start) // width) + 1
    for component, logs in errors.items():
        totals = [0] * count
        for log in logs:
            totals[int((log.time - incident.start) // width)] += 1
        samples = [(incident.start + i * width, float(n)) for i, n in enumerate(totals)]
        begun = _run_start(incident, interval, samples, _more)
        if begun is not None:
            since = next(log.time for log in logs if log.time >= begun)
            yield Abnormal(component=component, signal=Signal.ERROR_LOGS, since=since)


def _more(count: float, normal: Normal) -> bool:
    return count > normal.median and normal.is_abnormal(count)


def _pods(incident: Incident, interval: float) -> Iterator[Abnormal]:
    """Trouble while the recording starts is left out: the first minutes are normal."""
    earliest = min(incident.start + REFERENCE_SECONDS, incident.onset.time - interval)
    for event in incident.telemetry.pod_events:
        if event.reason not in NORMAL_REASONS and event.time >= earliest:
            yield Abnormal(
                component=event.service, signal=Signal.POD_STATE, since=event.time
            )
