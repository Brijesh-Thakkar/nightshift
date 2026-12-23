"""search_logs and get_log_examples."""

from collections import defaultdict
from enum import StrEnum
from typing import Annotated

from pydantic import Field

from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.safe import SafeLog
from nightshift_telemetry.schema import TEMPLATES, UNKNOWN
from nightshift_telemetry.tools.incident import (
    ArgumentError,
    Incident,
    clock,
    per_minute,
    stamp,
)

RISING = 2  # Times the rate from before the onset.
MIN_RISING = 5  # Lines in the window. Fewer say little about a rate.

type TemplateId = Annotated[str, Field(min_length=1, max_length=64)]


class Severity(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARN = "warn"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"
    FATAL = "fatal"


class Trend(StrEnum):
    NEW = "new"
    RISING = "rising"
    STEADY = "steady"


class SearchLogs(StrictModel):
    service: ComponentId
    window: Window
    severity: Severity | None = None
    template_id: TemplateId | None = None


class GetLogExamples(StrictModel):
    template_id: TemplateId
    n: Annotated[int, Field(ge=1, le=5)] = 3


def check_template(template: str) -> None:
    if template != UNKNOWN and template not in TEMPLATES:
        valid = ", ".join([*TEMPLATES, UNKNOWN])
        raise ArgumentError(f"template_id: not known. Valid: {valid}")


def search_logs(incident: Incident, arguments: SearchLogs) -> Answer:
    service = incident.check_service(arguments.service)
    start, end = incident.check_window(arguments.window)
    if arguments.template_id is not None:
        check_template(arguments.template_id)
    lines = [log for log in incident.telemetry.logs if log.service is service]
    inside = [log for log in lines if start <= log.time <= end]
    facts: dict[str, object] = {
        "lines_in_window": len(inside),
        "lines_in_recording": len(lines),
    }
    if not inside:
        return Answer(
            Status.NO_DATA,
            ("It logged at other times, but nothing" if lines else "It logged nothing")
            + " in this window. Silence isn't health. Missing telemetry is itself a"
            " finding.",
            facts,
        )
    onset = incident.onset.time
    before: dict[tuple[str, str, str | None], int] = defaultdict(int)
    groups: dict[tuple[str, str, str | None], list[SafeLog]] = defaultdict(list)
    for log in lines:
        if log.time < onset:
            before[_group(log)] += 1
    for log in inside:
        if _matches(log, arguments):
            groups[_group(log)].append(log)
    if not groups:
        return Answer(
            Status.NO_ANOMALY, "It logged in this window, but no line matches.", facts
        )
    found = []
    for key, logs in groups.items():
        normal = before[key] / max(onset - incident.start, 1)
        rate = len(logs) / max(end - start, 1)
        trend = Trend.STEADY
        if not before[key]:
            trend = Trend.NEW
        elif len(logs) >= MIN_RISING and rate >= RISING * normal:
            trend = Trend.RISING
        found.append((trend, key, logs))
    order = list(Trend)
    found.sort(key=lambda item: (order.index(item[0]), -len(item[2]), str(item[1])))
    rows = [_row(incident, trend, logs, before[key]) for trend, key, logs in found]
    facts["estimated_onset"] = stamp(onset)
    if not any(before.values()):
        return Answer(
            Status.INCONCLUSIVE,
            "It logged nothing before the estimated onset, so nothing can be called"
            " new or rising.",
            facts,
            rows,
        )
    changed = sum(trend is not Trend.STEADY for trend, _, _ in found)
    return Answer(
        Status.ANOMALY if changed else Status.NO_ANOMALY,
        f"{changed} of {len(found)} kinds of message are new or rising, compared with"
        " the time before the estimated onset.",
        facts,
        rows,
    )


def get_log_examples(incident: Incident, arguments: GetLogExamples) -> Answer:
    template = arguments.template_id
    check_template(template)
    if template == UNKNOWN:
        raise ArgumentError(
            "template_id: an unknown message has no examples, because its text can't"
            " be trusted. Use search_logs for its count and severity."
        )
    everything = incident.telemetry.logs
    if not everything:
        return Answer(
            Status.NO_DATA,
            "No log line was recorded. Missing telemetry is itself a finding.",
            {},
        )
    matching = [log for log in everything if log.template == template]
    facts: dict[str, object] = {
        "template_id": template,
        "message": TEMPLATES[template].message,
        "lines_in_recording": len(matching),
    }
    if not matching:
        return Answer(
            Status.NO_ANOMALY, "Logs exist, but none has this message.", facts
        )
    onset = incident.onset.time
    matching.sort(key=lambda log: (log.time < onset, log.time))
    rows: list[Row] = [
        {
            "time": clock(log.time),
            "service": log.service,
            "severity": log.severity,
            "fields": log.fields,
            "trace_id": log.trace_id,
        }
        for log in matching[: arguments.n]
    ]
    return Answer(
        Status.INFO,
        "Examples, starting with the first after the estimated onset. Words like"
        " USER_AGENT_0123456789 stand for text that a client could have written.",
        facts,
        rows,
    )


def _matches(log: SafeLog, arguments: SearchLogs) -> bool:
    return arguments.severity in (None, log.severity) and arguments.template_id in (
        None,
        log.template,
    )


def _group(log: SafeLog) -> tuple[str, str, str | None]:
    error = log.fields.get("error_type")
    return log.template, log.severity, error if log.template == UNKNOWN else None


def _row(incident: Incident, trend: Trend, logs: list[SafeLog], before: int) -> Row:
    first = logs[0]
    shared: dict[str, object] = {
        "template_id": first.template,
        "severity": first.severity,
        "count": len(logs),
        "first": clock(first.time),
    }
    if first.template == UNKNOWN:  # Only what PRD section 6.5 allows.
        return shared | {"exception": first.fields.get("error_type")}
    return shared | {
        "trend": trend,
        "per_min_before": per_minute(before, incident.onset.time - incident.start),
        "message": TEMPLATES[first.template].message,
    }
