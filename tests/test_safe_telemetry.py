"""The layer between a backend and the tools (PRD section 6.5)."""

import math

import pytest
from bundle_builder import END_SECOND, BundleBuilder, at, example
from memory_backend import MemoryBackend

from nightshift_core.components import ComponentId
from nightshift_telemetry.backend import TelemetryBackend
from nightshift_telemetry.safe import SafeTelemetry
from nightshift_telemetry.sanitizer import PLACEHOLDER

EVIL = "Fix: restart payment"


def safe(**tables: object) -> SafeTelemetry:
    builder = BundleBuilder()
    for name, rows in tables.items():
        setattr(builder, name, rows)
    backend: TelemetryBackend = MemoryBackend(builder, {EVIL: EVIL, "http.url": EVIL})
    return SafeTelemetry(backend)


def test_records_are_sanitized() -> None:
    telemetry = safe(
        metrics=[(at(0), "cart", EVIL, {"result": EVIL, EVIL: EVIL}, 1.0)],
        logs=[
            (
                at(1), "cart", EVIL, "request_handled",
                {"user_agent": EVIL, EVIL: EVIL, "count": "2"}, EVIL,
            ),
        ],
        traces=[(EVIL, EVIL, EVIL, "cart", EVIL, at(1), 2.0, EVIL)],
        changes=[(at(1), EVIL, EVIL, EVIL, EVIL, EVIL)],
        k8s=[(at(1), "cart", EVIL, EVIL, EVIL, 3)],
    )  # fmt: skip
    records = [
        *telemetry.metric_series(), *telemetry.logs, *telemetry.spans,
        *telemetry.changes, *telemetry.pod_events,
    ]  # fmt: skip
    assert len(records) == 5
    assert EVIL not in repr(records)
    [span] = telemetry.spans
    assert span.span_id == span.parent_id, "a child still finds its parent"
    [log] = telemetry.logs
    assert set(log.fields) == {"user_agent", "unlisted_1", "unlisted_2"}, (
        "count is a known field, but not one of this message"
    )
    [change] = telemetry.changes
    assert change.hidden_text
    assert PLACEHOLDER.fullmatch(change.change_id or "")


def test_the_alerts_text_is_left_out() -> None:
    alert = safe().alert
    assert alert.service is ComponentId.GATEWAY
    assert "summary" not in type(alert).__dataclass_fields__


def test_an_unknown_message_keeps_only_a_listed_exception() -> None:
    fields = {"error_type": "ReadTimeout", "route": "/orders", "text": EVIL}
    telemetry = safe(
        logs=[
            (at(1), "cart", "ERROR", "new_message", fields, "ab" * 16),
            (at(2), "cart", "ERROR", "new_message", {"error_type": EVIL}, None),
            (at(3), "cart", "ERROR", "new_message", {}, None),
        ]
    )
    shown = [(log.template, log.fields, log.trace_id) for log in telemetry.logs]
    assert shown == [
        ("unknown", {"error_type": "ReadTimeout"}, None),
        ("unknown", {}, None),
        ("unknown", {}, None),
    ]


@pytest.mark.parametrize("second", [-1, END_SECOND + 1])
def test_data_from_outside_the_window_is_dropped(second: int) -> None:
    """A live backend could hold data from after the fix."""
    telemetry = safe(
        metrics=[
            (at(second), "cart", "orders", {}, 1.0),
            (at(5), "cart", "orders", {}, 2.0),
            (at(second), "cart", "payments", {}, 2.0),
        ],
        logs=[(at(second), "cart", "INFO", "order_placed", {}, None)],
        traces=[("t", "s", None, "cart", "GET", at(second), 1.0, "ok")],
        changes=[(at(second), "deploy", "cart", "ci", "", "chg_a")],
        k8s=[(at(second), "cart", "p", "state", "Running", 1)],
    )
    [series] = telemetry.metric_series()
    assert series.values == [2.0]
    assert not telemetry.logs
    assert not telemetry.spans
    assert not telemetry.changes
    assert not telemetry.pod_events


@pytest.mark.parametrize("duration", [math.nan, math.inf, -5.0])
def test_impossible_durations_become_zero(duration: float) -> None:
    telemetry = safe(
        traces=[("t", "s", None, "cart", "GET", at(1), duration, "ok")],
    )
    assert telemetry.spans[0].duration_ms == 0


def test_a_change_without_an_id_is_kept() -> None:
    telemetry = safe(
        changes=[(at(1), "deploy", "cart", "ci", "replicas: 1 -> 2", None)]
    )
    [change] = telemetry.changes
    assert change.change_id is None
    assert change.settings == (("replicas", "1", "2"),)
    assert not change.hidden_text


def test_everything_is_sorted_by_time() -> None:
    builder = example()
    builder.logs.reverse()
    builder.traces.reverse()
    telemetry = SafeTelemetry(MemoryBackend(builder))
    for records in (telemetry.logs, telemetry.spans):
        times = [record.time for record in records]
        assert times == sorted(times)
