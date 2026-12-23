"""What a telemetry backend offers, for a recorded incident or a live system.

Everything here is raw. Only the sanitizer (safe.py), the baselines and the operator's
view may use it. The tools never see it (PRD section 6.5).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from nightshift_core.alert import Alert
from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window


@dataclass(frozen=True, slots=True)
class MetricSeries:
    """Times are seconds since 1970 in UTC. A value is None if it wasn't recorded."""

    service: ComponentId
    metric: str
    labels: tuple[tuple[str, str], ...]
    times: list[float]
    values: list[float | None]


@dataclass(frozen=True, slots=True)
class LogLine:
    time: float
    service: ComponentId
    severity: str
    template_id: str
    fields: Mapping[str, str | None]
    trace_id: str | None


@dataclass(frozen=True, slots=True)
class Span:
    """A bundle has no span attributes, so they are always empty in replay."""

    start: float
    service: ComponentId
    duration_ms: float
    status: str
    trace_id: str
    span_id: str
    parent_id: str | None
    operation: str
    attributes: Mapping[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Change:
    time: float
    kind: str
    target: str
    actor_role: str
    summary: str
    diff_ref: str | None


@dataclass(frozen=True, slots=True)
class PodEvent:
    time: float
    service: ComponentId
    pod: str
    kind: str
    reason: str
    count: int


class TelemetryBackend(Protocol):
    """One incident, read-only. No method takes a query, a path or a URL (AGT-05).

    A backend must never offer data from after the window, because it could show
    what the fix changed.
    """

    @property
    def alert(self) -> Alert: ...

    @property
    def window(self) -> Window: ...

    @property
    def services(self) -> tuple[ComponentId, ...]: ...

    def metric_series(self) -> Sequence[MetricSeries]: ...

    def logs(self) -> Sequence[LogLine]: ...

    def spans(self) -> Sequence[Span]: ...

    def changes(self) -> Sequence[Change]: ...

    def pod_events(self) -> Sequence[PodEvent]: ...
