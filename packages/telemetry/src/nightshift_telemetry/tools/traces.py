"""find_traces and get_trace."""

from collections import defaultdict
from enum import StrEnum
from typing import Annotated

from pydantic import Field

from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.safe import SafeSpan
from nightshift_telemetry.tools.incident import (
    ArgumentError,
    Incident,
    clock,
    p95,
    percent,
    stamp,
    tidy,
)

MIN_SPANS = 5  # The same minimum, and the same multiple, as in baseline B1.
SLOWER = 3
MAX_TRACES = 30


class Kind(StrEnum):
    SLOW = "slow"
    ERROR = "error"


class FindTraces(StrictModel):
    service: ComponentId
    window: Window
    kind: Kind


class GetTrace(StrictModel):
    trace_id: Annotated[str, Field(min_length=1, max_length=64)]


def find_traces(incident: Incident, arguments: FindTraces) -> Answer:
    service = incident.check_service(arguments.service)
    start, end = incident.check_window(arguments.window)
    spans = [span for span in incident.telemetry.spans if span.service is service]
    inside = [span for span in spans if start <= span.time <= end]
    before = [span for span in spans if span.time < incident.onset.time]
    facts: dict[str, object] = {
        "spans_in_window": len(inside),
        "spans_before_onset": len(before),
    }
    if not inside:
        return Answer(
            Status.NO_DATA,
            ("It has spans at other times, but none" if spans else "It has no span")
            + " in this window. Missing telemetry is itself a finding.",
            facts,
        )
    if arguments.kind is Kind.SLOW:
        status, finding = _judge_latency(before, inside, facts)
        chosen = sorted(inside, key=lambda span: -span.duration_ms)
    else:
        status, finding = _judge_errors(before, inside, facts)
        chosen = [span for span in inside if span.status == "error"]
    best: dict[str, SafeSpan] = {}
    for span in chosen:  # The first span of each trace is its slowest or earliest.
        best.setdefault(span.trace_id, span)
    facts["matching_traces"] = len(best)
    traces = incident.traces
    rows: list[Row] = []
    for trace_id, span in list(best.items())[:MAX_TRACES]:
        root = _root(traces[trace_id])
        rows.append(
            {
                "trace_id": trace_id,
                "time": clock(span.time),
                "operation": span.operation,
                "duration_ms": tidy(span.duration_ms),
                "status": span.status,
                "root": f"{root.service} {root.operation}",
                "root_ms": tidy(root.duration_ms),
                "spans": len(traces[trace_id]),
            }
        )
    return Answer(status, finding, facts, rows)


def _judge_latency(
    before: list[SafeSpan], inside: list[SafeSpan], facts: dict[str, object]
) -> tuple[Status, str]:
    normal = p95([span.duration_ms for span in before])
    now = p95([span.duration_ms for span in inside])
    facts |= {"p95_ms_before_onset": tidy(normal), "p95_ms_in_window": tidy(now)}
    if normal is None or now is None or min(len(before), len(inside)) < MIN_SPANS:
        return Status.INCONCLUSIVE, "There are too few spans to compare latency."
    if now > SLOWER * normal:
        return (
            Status.ANOMALY,
            f"The 95th percentile is more than {SLOWER} times its value from before"
            " the estimated onset. The slowest traces come first.",
        )
    return (
        Status.NO_ANOMALY,
        f"The 95th percentile is at most {SLOWER} times its value from before the"
        " estimated onset. The slowest traces are listed anyway.",
    )


def _judge_errors(
    before: list[SafeSpan], inside: list[SafeSpan], facts: dict[str, object]
) -> tuple[Status, str]:
    old = sum(span.status == "error" for span in before)
    new = sum(span.status == "error" for span in inside)
    facts |= {
        "error_percent_before_onset": percent(old, len(before)),
        "error_percent_in_window": percent(new, len(inside)),
    }
    if not new:
        return Status.NO_ANOMALY, "It has spans in this window, and none failed."
    if not before:
        return Status.INCONCLUSIVE, "Spans failed, but none is from before the onset."
    if new / len(inside) > 2 * old / len(before):
        return (
            Status.ANOMALY,
            "The share of failed spans more than doubled since the estimated onset.",
        )
    return Status.NO_ANOMALY, "Spans failed about as often before the onset."


def _root(spans: list[SafeSpan]) -> SafeSpan:
    """Return the longest span without a recorded parent, or the longest of all."""
    known = {span.span_id for span in spans}
    tops = [span for span in spans if span.parent_id not in known]
    return max(tops or spans, key=lambda span: span.duration_ms)


def get_trace(incident: Incident, arguments: GetTrace) -> Answer:
    spans = incident.traces.get(arguments.trace_id)
    if spans is None:
        raise ArgumentError(
            "trace_id: no such trace. Copy an ID from find_traces or get_log_examples."
        )
    root = _root(spans)
    children: dict[str, list[SafeSpan]] = defaultdict(list)
    for span in spans:
        if span.parent_id is not None and span is not root:
            children[span.parent_id].append(span)
    critical = _critical_path(root, children)
    numbers = {id(span): number for number, span in enumerate(spans, 1)}
    by_id = {span.span_id: numbers[id(span)] for span in spans}
    first = spans[0].time
    order = sorted(
        spans,
        key=lambda s: (id(s) not in critical, s.status != "error", -s.duration_ms),
    )
    rows: list[Row] = []
    for span in order:
        row: dict[str, object] = {
            "n": numbers[id(span)],
            "parent": by_id.get(span.parent_id or ""),
            "service": span.service,
            "operation": span.operation,
            "start_ms": tidy((span.time - first) * 1000),
            "duration_ms": tidy(span.duration_ms),
            "self_ms": tidy(_self_time(span, children[span.span_id])),
            "status": span.status,
            "critical": id(span) in critical,
        }
        if span.attributes:
            row["attributes"] = span.attributes
        rows.append(row)
    lost = sum(s.parent_id is not None and s.parent_id not in by_id for s in spans)
    return Answer(
        Status.INFO,
        "Spans of one trace. Those on the critical path come first, then failed ones,"
        " then the longest. `parent` is the `n` of another span.",
        {
            "trace_id": arguments.trace_id,
            "start": stamp(first),
            "spans": len(spans),
            "spans_with_a_lost_parent": lost,
        },
        rows,
    )


def _critical_path(root: SafeSpan, children: dict[str, list[SafeSpan]]) -> set[int]:
    """Follow the child that ends last, from the root down."""
    path = {id(root)}
    span = root
    while True:
        below = [s for s in children.get(span.span_id, ()) if id(s) not in path]
        if not below:
            return path
        span = max(below, key=lambda s: s.time * 1000 + s.duration_ms)
        path.add(id(span))


def _self_time(span: SafeSpan, children: list[SafeSpan]) -> float:
    """Return the part of a span in which none of its children ran, in ms."""
    end = span.time * 1000 + span.duration_ms
    reached = span.time * 1000
    busy = 0.0
    for child in sorted(children, key=lambda s: s.time):
        begin = max(reached, child.time * 1000)
        finish = min(end, child.time * 1000 + child.duration_ms)
        if finish > begin:
            busy += finish - begin
            reached = finish
    return max(0.0, span.duration_ms - busy)
