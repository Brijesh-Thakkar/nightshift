"""Sanitized telemetry. It is the only thing that a tool ever gets (PRD section 6.5).

These records have their own types. A tool that is written for them can't be handed a
raw record by mistake, because mypy would refuse it.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from nightshift_core.alert import Objective
from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_telemetry.backend import (
    Change,
    LogLine,
    MetricSeries,
    PodEvent,
    Span,
    TelemetryBackend,
)
from nightshift_telemetry.sanitizer import Sanitizer
from nightshift_telemetry.schema import SCHEMA, TEMPLATES, UNKNOWN, Section


@dataclass(frozen=True, slots=True)
class SafeAlert:
    """The alert's summary is free text, so it is left out."""

    objective: Objective
    service: ComponentId
    fired_at: datetime
    observed: float
    target: float


@dataclass(frozen=True, slots=True)
class SafeSeries:
    service: ComponentId
    metric: str
    labels: Mapping[str, str]
    times: list[float]
    values: list[float | None]


@dataclass(frozen=True, slots=True)
class SafeLog:
    """An unknown message has no trace ID, and no field but a listed exception."""

    time: float
    service: ComponentId
    severity: str
    template: str
    fields: Mapping[str, str]
    trace_id: str | None


@dataclass(frozen=True, slots=True)
class SafeSpan:
    time: float
    service: ComponentId
    duration_ms: float
    status: str
    trace_id: str
    span_id: str
    parent_id: str | None
    operation: str
    attributes: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class SafeChange:
    """`hidden_text` says that the summary held more than known settings."""

    time: float
    kind: str
    target: str
    actor_role: str
    change_id: str | None
    settings: tuple[tuple[str, str, str], ...]
    hidden_text: bool


@dataclass(frozen=True, slots=True)
class SafePodEvent:
    time: float
    service: ComponentId
    pod: str
    kind: str
    reason: str
    count: int


class SafeTelemetry:
    """Reads each table once, drops what lies outside the window and sanitizes it."""

    def __init__(self, backend: TelemetryBackend) -> None:
        self._backend = backend
        alert = backend.alert
        self._clean = Sanitizer(alert.incident_id)
        self.alert = SafeAlert(
            alert.objective,
            alert.service,
            alert.fired_at,
            alert.observed,
            alert.target,
        )
        self.window: Window = backend.window
        self.services = backend.services
        self._start = self.window.start.timestamp()
        self._end = self.window.end.timestamp()

    def metric_series(self) -> list[SafeSeries]:
        return self._series

    @cached_property
    def _series(self) -> list[SafeSeries]:
        found = [self._safe_series(raw) for raw in self._backend.metric_series()]
        return [series for series in found if series.times]

    @cached_property
    def logs(self) -> list[SafeLog]:
        found = [self._log(r) for r in self._backend.logs() if self._inside(r.time)]
        return sorted(found, key=lambda log: log.time)

    @cached_property
    def spans(self) -> list[SafeSpan]:
        found = [self._span(r) for r in self._backend.spans() if self._inside(r.start)]
        return sorted(found, key=lambda span: span.time)

    @cached_property
    def changes(self) -> list[SafeChange]:
        raw = self._backend.changes()
        found = [self._change(change) for change in raw if self._inside(change.time)]
        return sorted(found, key=lambda change: change.time)

    @cached_property
    def pod_events(self) -> list[SafePodEvent]:
        raw = self._backend.pod_events()
        found = [self._pod_event(event) for event in raw if self._inside(event.time)]
        return sorted(found, key=lambda event: event.time)

    def _inside(self, time: float) -> bool:
        return self._start <= time <= self._end

    def _safe_series(self, raw: MetricSeries) -> SafeSeries:
        pairs = zip(raw.times, raw.values, strict=True)
        kept = [(time, value) for time, value in pairs if self._inside(time)]
        return SafeSeries(
            service=raw.service,
            metric=self._clean.metric(raw.metric),
            labels=self._clean.fields(Section.METRIC_LABELS, dict(raw.labels)),
            times=[time for time, _ in kept],
            values=[value for _, value in kept],
        )

    def _log(self, raw: LogLine) -> SafeLog:
        value = self._clean.value
        template = self._clean.template(raw.template_id)
        if template == UNKNOWN:
            error = raw.fields.get("error_type")
            fields = {"error_type": error} if error in SCHEMA.exceptions else {}
            trace_id = None
        else:
            allowed = TEMPLATES[template].fields
            fields = self._clean.fields(Section.LOG_FIELDS, raw.fields, allowed)
            trace_id = raw.trace_id and value(
                Section.LOG_COLUMNS, "trace_id", raw.trace_id
            )
        return SafeLog(
            time=raw.time,
            service=raw.service,
            severity=value(Section.LOG_COLUMNS, "severity", raw.severity),
            template=template,
            fields=fields,
            trace_id=trace_id,
        )

    def _span(self, raw: Span) -> SafeSpan:
        def value(name: str, text: str) -> str:
            return self._clean.value(Section.SPAN_COLUMNS, name, text)

        return SafeSpan(
            time=raw.start,
            service=raw.service,
            duration_ms=_duration(raw.duration_ms),
            status=value("status", raw.status),
            trace_id=value("trace_id", raw.trace_id),
            span_id=value("span_id", raw.span_id),
            parent_id=raw.parent_id and value("parent_id", raw.parent_id),
            operation=value("operation", raw.operation),
            attributes=self._clean.fields(Section.SPAN_ATTRIBUTES, raw.attributes),
        )

    def _change(self, raw: Change) -> SafeChange:
        def value(name: str, text: str) -> str:
            return self._clean.value(Section.CHANGE_FIELDS, name, text)

        settings, hidden_text = self._clean.settings(raw.summary)
        return SafeChange(
            time=raw.time,
            kind=value("kind", raw.kind),
            target=value("target", raw.target),
            actor_role=value("actor_role", raw.actor_role),
            change_id=raw.diff_ref and value("diff_ref", raw.diff_ref),
            settings=settings,
            hidden_text=hidden_text,
        )

    def _pod_event(self, raw: PodEvent) -> SafePodEvent:
        def value(name: str, text: str) -> str:
            return self._clean.value(Section.POD_FIELDS, name, text)

        return SafePodEvent(
            time=raw.time,
            service=raw.service,
            pod=value("pod", raw.pod),
            kind=value("kind", raw.kind),
            reason=value("reason", raw.reason),
            count=raw.count,
        )


def _duration(value: float) -> float:
    return value if math.isfinite(value) and value >= 0 else 0.0
