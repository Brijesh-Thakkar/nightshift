"""What every tool shares: the incident, its limits, and how numbers are written."""

import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from functools import cached_property

import numpy as np

from nightshift_core.components import ComponentId, ComponentKind, kind_of
from nightshift_core.manifest import Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.onset import Onset, estimate_onset
from nightshift_telemetry.safe import SafeSpan, SafeTelemetry


class ArgumentError(Exception):
    """An argument doesn't fit this incident. The text is short and is shown."""


class NoArguments(StrictModel):
    pass


class Incident:
    def __init__(self, telemetry: SafeTelemetry) -> None:
        self.telemetry = telemetry
        self.start = telemetry.window.start.timestamp()
        self.end = telemetry.window.end.timestamp()

    @cached_property
    def onset(self) -> Onset:
        return estimate_onset(self.telemetry)

    @cached_property
    def components(self) -> list[ComponentId]:
        """The recorded services, and everything that isn't a service."""
        return [
            component
            for component in ComponentId
            if component in self.telemetry.services
            or kind_of(component) is not ComponentKind.SERVICE
        ]

    @cached_property
    def metrics(self) -> dict[str, list[ComponentId]]:
        """Each recorded metric, and the components that report it."""
        found: dict[str, set[ComponentId]] = {}
        for series in self.telemetry.metric_series():
            found.setdefault(series.metric, set()).add(series.service)
        return {name: sorted(found[name]) for name in sorted(found)}

    @cached_property
    def traces(self) -> dict[str, list[SafeSpan]]:
        found: dict[str, list[SafeSpan]] = {}
        for span in self.telemetry.spans:
            found.setdefault(span.trace_id, []).append(span)
        return found

    def check_service(self, service: ComponentId) -> ComponentId:
        if service not in self.components:
            valid = ", ".join(self.components)
            raise ArgumentError(f"service: not part of this incident. Valid: {valid}")
        return service

    def check_window(self, window: Window) -> tuple[float, float]:
        start, end = window.start.timestamp(), window.end.timestamp()
        if start < self.start or end > self.end:
            raise ArgumentError(
                f"window: must lie between {stamp(self.start)} and {stamp(self.end)}"
            )
        return start, end


def stamp(time: float) -> str:
    return datetime.fromtimestamp(time, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def clock(time: float) -> str:
    """The time of day in UTC. Clear enough, as an incident lasts two hours at most."""
    return datetime.fromtimestamp(time, UTC).strftime("%H:%M:%S")


def tidy(value: float | None) -> float | None:
    """Round to four digits. JSON has no infinity or NaN, so those become null."""
    if value is None or not math.isfinite(value):
        return None
    rounded = float(f"{value:.4g}")
    return int(rounded) if rounded.is_integer() and abs(rounded) < 1e15 else rounded


def p95(values: Sequence[float]) -> float | None:
    return float(np.percentile(values, 95)) if values else None


def per_minute(count: int, seconds: float) -> float | None:
    return tidy(count * 60 / seconds) if seconds > 0 else None


def percent(part: int, whole: int) -> float | None:
    return tidy(100 * part / whole) if whole else None


def names(components: Iterable[ComponentId]) -> list[str]:
    return [component.value for component in components]
