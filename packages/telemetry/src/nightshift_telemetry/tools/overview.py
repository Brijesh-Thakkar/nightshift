"""get_alert_context, get_service_graph, list_changes and get_change_diff."""

from typing import Annotated

from pydantic import Field

from nightshift_core.alert import Objective
from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.graph import Calls, build_graph
from nightshift_telemetry.schema import SCHEMA
from nightshift_telemetry.tools.incident import (
    ArgumentError,
    Incident,
    NoArguments,
    clock,
    names,
    p95,
    per_minute,
    percent,
    stamp,
    tidy,
)

# From lab/deploy/objectives.yaml. The alert repeats the target that applied.
OBJECTIVES = {
    Objective.CHECKOUT_SUCCESS: "Successful checkouts in percent, at least 99",
    Objective.GATEWAY_P95_LATENCY: "95th percentile latency of the gateway in ms,"
    " at most 500",
    Objective.ORDER_NOTIFICATION: "Placed orders whose notification went out within"
    " 30 seconds, in percent, at least 99",
}


class ListChanges(StrictModel):
    window: Window
    service: ComponentId | None = None


class GetChangeDiff(StrictModel):
    change_id: Annotated[str, Field(min_length=1, max_length=64)]


def get_alert_context(incident: Incident, arguments: NoArguments) -> Answer:
    telemetry = incident.telemetry
    alert, onset = telemetry.alert, incident.onset
    reporting = {
        "metrics": {s.service for s in telemetry.metric_series()},
        "logs": {log.service for log in telemetry.logs},
        "traces": {span.service for span in telemetry.spans},
    }
    facts: dict[str, object] = {
        "alert": {
            "objective": alert.objective,
            "service": alert.service,
            "fired_at": stamp(alert.fired_at.timestamp()),
            "observed": tidy(alert.observed),
            "target": tidy(alert.target),
        },
        "objectives": {name.value: text for name, text in OBJECTIVES.items()},
        "window": {"start": stamp(incident.start), "end": stamp(incident.end)},
        "estimated_onset": stamp(onset.time) if onset.found else None,
        "services": names(telemetry.services),
        "services_without": {
            kind: names(s for s in telemetry.services if s not in found)
            for kind, found in reporting.items()
        },
    }
    rows: list[Row] = [
        {"metric": metric, "reported_by": names(components)}
        for metric, components in incident.metrics.items()
    ]
    return Answer(
        Status.INFO,
        "The alert, the objectives, the recorded time and the metrics that exist.",
        facts,
        rows,
    )


def get_service_graph(incident: Incident, arguments: NoArguments) -> Answer:
    spans, onset = incident.telemetry.spans, incident.onset.time
    if not spans:
        return Answer(
            Status.NO_DATA,
            "No trace was recorded, so the dependencies are unknown. Missing"
            " telemetry is itself a finding.",
            {},
        )
    graph = build_graph(spans, onset)

    def both(before: object, after: object) -> list[object]:
        return [before, after]

    def errors(calls: Calls) -> float | None:
        return percent(calls.errors, len(calls.durations))

    edges = sorted(graph.edges, key=lambda edge: -(errors(edge.after) or 0))
    rows: list[Row] = [
        {
            "from": edge.caller,
            "to": edge.callee,
            "calls_per_min": both(
                per_minute(len(edge.before.durations), onset - incident.start),
                per_minute(len(edge.after.durations), incident.end - onset),
            ),
            "error_percent": both(errors(edge.before), errors(edge.after)),
            "p95_ms": both(
                tidy(p95(edge.before.durations)), tidy(p95(edge.after.durations))
            ),
        }
        for edge in edges
    ]
    seen = {span.service for span in spans}
    return Answer(
        Status.INFO,
        "Dependencies seen in traces. Each pair of numbers is before and after the"
        " estimated onset. A call that never arrived shows no edge, and normal"
        " traces can be sampled, so rates are rough.",
        {
            "estimated_onset": stamp(onset),
            "services_without_traces": names(
                s for s in incident.telemetry.services if s not in seen
            ),
            "spans_with_a_lost_parent": graph.lost_parents,
        },
        rows,
    )


def list_changes(incident: Incident, arguments: ListChanges) -> Answer:
    start, end = incident.check_window(arguments.window)
    if arguments.service is not None:
        incident.check_service(arguments.service)
    everything = incident.telemetry.changes
    if not everything:
        return Answer(
            Status.NO_DATA,
            "The change log has no entry for the whole recording. It may be missing,"
            " so this doesn't show that nothing changed.",
            {},
        )
    inside = [change for change in everything if start <= change.time <= end]
    shown = [
        change
        for change in inside
        if arguments.service in (None, SCHEMA.service_of(change.target))
    ]
    hidden = len(everything) - len(shown)
    facts = {
        "changes_in_window": len(inside),
        "changes_in_recording": len(everything),
        "hidden_by_service": len(inside) - len(shown),
        "hidden_by_window": len(everything) - len(inside),
    }
    others = f" The filters hide {hidden} other change{'s' * (hidden != 1)}."
    if not shown:
        return Answer(
            Status.NO_ANOMALY,
            "The change log works, but nothing matches." + others * (hidden > 0),
            facts,
        )
    fired = incident.telemetry.alert.fired_at.timestamp()
    rows: list[Row] = [
        {
            "change_id": change.change_id,
            "time": clock(change.time),
            "minutes_before_alert": tidy((fired - change.time) / 60),
            "kind": change.kind,
            "target": change.target,
            "service": SCHEMA.service_of(change.target),
            "actor_role": change.actor_role,
            "settings_shown": len(change.settings),
        }
        for change in shown
    ]
    return Answer(
        Status.INFO,
        "Changes in the order they happened. A change near the onset isn't"
        " necessarily the cause." + others * (hidden > 0),
        facts,
        rows,
    )


def get_change_diff(incident: Incident, arguments: GetChangeDiff) -> Answer:
    changes = {c.change_id: c for c in incident.telemetry.changes if c.change_id}
    change = changes.get(arguments.change_id)
    if change is None:
        valid = ", ".join(list(changes)[:20]) or "none, no change has an ID"
        raise ArgumentError(f"change_id: unknown. Valid: {valid}")
    facts: dict[str, object] = {
        "change_id": change.change_id,
        "time": stamp(change.time),
        "kind": change.kind,
        "target": change.target,
        "actor_role": change.actor_role,
        "has_hidden_text": change.hidden_text,
    }
    if not change.settings:
        return Answer(
            Status.NO_DATA,
            "No setting could be read from this change. Its text is hidden, because"
            " anybody could have written it.",
            facts,
        )
    rows: list[Row] = [
        {"setting": name, "old": old, "new": new} for name, old, new in change.settings
    ]
    return Answer(Status.INFO, "Settings before and after the change.", facts, rows)
