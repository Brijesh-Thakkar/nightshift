"""get_workload_state and get_db_health."""

from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.safe import SafePodEvent, SafeSpan
from nightshift_telemetry.schema import SCHEMA
from nightshift_telemetry.tools.incident import (
    Incident,
    clock,
    p95,
    stamp,
    tidy,
)
from nightshift_telemetry.tools.metrics import Aggregate, summarize, worst
from nightshift_telemetry.tools.traces import MIN_SPANS, SLOWER

DB_METRICS = "db."
NORMAL_REASONS = frozenset(
    {
        "Completed", "ContainerCreating", "Created", "Pending", "Pulled", "Pulling",
        "Ready", "Running", "ScalingReplicaSet", "Scheduled", "Started", "Succeeded",
    }
)  # fmt: skip


class GetWorkloadState(StrictModel):
    service: ComponentId
    window: Window


class GetDbHealth(StrictModel):
    window: Window


def get_workload_state(incident: Incident, arguments: GetWorkloadState) -> Answer:
    service = incident.check_service(arguments.service)
    start, end = incident.check_window(arguments.window)
    events = [e for e in incident.telemetry.pod_events if e.service is service]
    known = [event for event in events if event.time <= end]
    kinds = {event.kind for event in events}
    facts: dict[str, object] = {
        "events_in_window": sum(event.time >= start for event in known),
        "not_recorded": [kind for kind in ("limit", "probe") if kind not in kinds],
    }
    if not known:
        return Answer(
            Status.NO_DATA,
            "Nothing was recorded about its pods up to the end of this window."
            " Missing telemetry is itself a finding.",
            facts,
        )
    groups: dict[tuple[str, str, str], list[SafePodEvent]] = {}
    for event in known:
        groups.setdefault((event.pod, event.kind, event.reason), []).append(event)
    # A state holds until the next one, so the last from before the window counts too.
    last = {event.pod: event for event in known if event.kind == "state"}
    rows: list[tuple[bool, Row]] = []
    for (pod, kind, reason), found in groups.items():
        inside = [event for event in found if event.time >= start]
        current = last.get(pod) is found[-1]
        if not inside and not current:
            continue
        odd = reason not in NORMAL_REASONS
        row: Row = {
            "pod": pod,
            "kind": kind,
            "reason": reason,
            "count_in_window": sum(event.count for event in inside),
            "first": clock(found[0].time),
            "last": clock(found[-1].time),
            "current_state": current,
        }
        rows.append((odd, row))
    if not rows:
        return Answer(
            Status.NO_DATA,
            "Its pods have older events, but no state and nothing in this window.",
            facts,
        )
    rows.sort(key=lambda item: not item[0])
    odd_rows = sum(odd for odd, _ in rows)
    return Answer(
        Status.ANOMALY if odd_rows else Status.NO_ANOMALY,
        f"{odd_rows} of {len(rows)} kinds of pod state or event aren't part of a"
        " normal start or run.",
        facts,
        [row for _, row in rows],
    )


def get_db_health(incident: Incident, arguments: GetDbHealth) -> Answer:
    start, end = incident.check_window(arguments.window)
    found: list[tuple[Status, Row]] = []
    metrics = [name for name in incident.metrics if name.startswith(DB_METRICS)]
    for metric in metrics:
        for service in incident.metrics[metric]:
            for series in incident.telemetry.metric_series():
                if series.service is not service or series.metric != metric:
                    continue
                part = summarize(incident, [series], start, end, Aggregate.AVG)
                row = {
                    "service": service,
                    "metric": metric,
                    "labels": series.labels,
                    "status": part.status,
                    "baseline_median": part.facts.get("baseline_median"),
                    "window_max": part.facts.get("window_max"),
                }
                found.append((part.status, row))
    found += _commands(incident, start, end)
    order = [Status.ANOMALY, Status.NO_DATA, Status.INCONCLUSIVE, Status.NO_ANOMALY]
    found.sort(key=lambda item: order.index(item[0]))
    facts: dict[str, object] = {
        "pool_metrics": len(metrics),
        "not_recorded": ["locks", "query text"],
        "estimated_onset": stamp(incident.onset.time),
    }
    status = worst([status for status, _ in found])
    if status is Status.NO_DATA:
        finding = (
            "No pool metric and no database span has data in this window. Missing"
            " telemetry is itself a finding."
        )
    else:
        odd = sum(status is Status.ANOMALY for status, _ in found)
        finding = (
            f"{odd} of {len(found)} pool metrics and kinds of command are abnormal."
            " Locks aren't recorded, so nothing is known about them."
        )
    return Answer(status, finding, facts, [row for _, row in found])


def _commands(incident: Incident, start: float, end: float) -> list[tuple[Status, Row]]:
    """Compare the time of each kind of command. The query text is never recorded."""
    groups: dict[tuple[ComponentId, str], list[SafeSpan]] = {}
    for span in incident.telemetry.spans:
        if SCHEMA.store_of(span.operation) is ComponentId.POSTGRES:
            groups.setdefault((span.service, span.operation), []).append(span)
    found: list[tuple[Status, Row]] = []
    for (service, command), spans in sorted(groups.items()):
        before = [s.duration_ms for s in spans if s.time < incident.onset.time]
        inside = [s.duration_ms for s in spans if start <= s.time <= end]
        normal, now = p95(before), p95(inside)
        if now is None:
            status = Status.NO_DATA
        elif normal is None or min(len(before), len(inside)) < MIN_SPANS:
            status = Status.INCONCLUSIVE
        else:
            slow = now > SLOWER * normal
            status = Status.ANOMALY if slow else Status.NO_ANOMALY
        row = {
            "service": service,
            "command": command,
            "status": status,
            "count_in_window": len(inside),
            "p95_ms_before_onset": tidy(normal),
            "p95_ms_in_window": tidy(now),
        }
        found.append((status, row))
    return found
