"""A second backend, made from the rows of a BundleBuilder, without any file.

It shows that the contract tests don't depend on replay. It also has span attributes,
which a bundle lacks and a live system has.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bundle_builder import ALERT_SECOND, END_SECOND, BundleBuilder, at

from nightshift_core.alert import Alert, Objective
from nightshift_core.components import ComponentId
from nightshift_core.manifest import Window
from nightshift_telemetry.backend import Change, LogLine, MetricSeries, PodEvent, Span


def seconds(time: object) -> float:
    assert isinstance(time, datetime)
    return time.timestamp()


@dataclass
class MemoryBackend:
    builder: BundleBuilder
    attributes: Mapping[str, str | None] = field(default_factory=dict)
    summary: str = "Checkout success is below its objective."

    @property
    def alert(self) -> Alert:
        return Alert(
            schema_version="1.0",
            incident_id=self.builder.incident_id,
            objective=Objective.CHECKOUT_SUCCESS,
            service=ComponentId(self.builder.alert_service),
            fired_at=at(ALERT_SECOND),
            observed=91.5,
            target=99.0,
            summary=self.summary,
        )

    @property
    def window(self) -> Window:
        return Window(start=at(0), end=at(END_SECOND))

    @property
    def services(self) -> tuple[ComponentId, ...]:
        return tuple(ComponentId(name) for name in self.builder.services)

    def metric_series(self) -> list[MetricSeries]:
        found: dict[Any, list[Any]] = defaultdict(list)
        for time, service, metric, labels, value in self.builder.metrics:
            assert isinstance(labels, dict)
            key = (service, metric, tuple(sorted(labels.items())))
            found[key].append((seconds(time), value))
        return [
            MetricSeries(
                ComponentId(service),
                metric,
                labels,
                [time for time, _ in rows],
                [value for _, value in rows],
            )
            for (service, metric, labels), rows in sorted(found.items())
        ]

    def logs(self) -> list[LogLine]:
        rows: list[Any] = self.builder.logs
        return [LogLine(seconds(t), ComponentId(s), *rest) for t, s, *rest in rows]

    def spans(self) -> list[Span]:
        rows: list[Any] = self.builder.traces
        return [
            Span(
                start=seconds(start),
                service=ComponentId(service),
                duration_ms=duration,
                status=status,
                trace_id=trace,
                span_id=span,
                parent_id=parent,
                operation=operation,
                attributes=self.attributes,
            )
            for trace, span, parent, service, operation, start, duration, status in rows
        ]

    def changes(self) -> list[Change]:
        rows: list[Any] = self.builder.changes
        return [Change(seconds(time), *rest) for time, *rest in rows]

    def pod_events(self) -> list[PodEvent]:
        rows: list[Any] = self.builder.k8s
        return [PodEvent(seconds(t), ComponentId(s), *rest) for t, s, *rest in rows]
