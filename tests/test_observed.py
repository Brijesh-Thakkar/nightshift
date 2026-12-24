"""What the verifier is told about each component (PRD section 6.1, step 4)."""

from collections.abc import Callable

import pytest
from bundle_builder import (
    END_SECOND,
    FAULT_SECOND,
    STEP,
    BundleBuilder,
    Row,
    at,
    series,
    steady,
    step,
)
from memory_backend import MemoryBackend
from tool_incident import WINDOW, incident, order, span, trace_id

from nightshift_core.components import ComponentId
from nightshift_telemetry.toolbox import Toolbox
from nightshift_telemetry.triage import Observed, Signal

ZERO = at(0).timestamp()


def observe(builder: BundleBuilder) -> Observed:
    return Toolbox(MemoryBackend(builder)).observe()


def signals(builder: BundleBuilder, component: str) -> dict[str, float]:
    """The start of each signal of a component, in seconds since the recording began."""
    found: dict[str, float] = {}
    for item in observe(builder).abnormal:
        if item.component == component:
            found[item.signal.value] = item.since - ZERO
    return found


def quiet(**changes: list[Row]) -> BundleBuilder:
    """Only the gateway moves, so any other signal comes from `changes`."""
    metrics = series("gateway", "error_rate", step(steady(1, 0.5), steady(30)))
    rows = {"metrics": metrics, **changes}
    if "metrics" in changes:
        rows["metrics"] = [*metrics, *changes["metrics"]]
    return BundleBuilder(**rows)  # type: ignore[arg-type]


def test_the_example_incident() -> None:
    observed = observe(incident())
    assert observed.alert_service is ComponentId.GATEWAY
    assert observed.interval == STEP
    assert observed.onset == ZERO + FAULT_SECOND
    edges = {(edge.caller.value, edge.callee.value) for edge in observed.edges}
    assert ("checkout", "inventory") in edges
    for component in ("inventory", "checkout", "gateway"):
        since = observed.since(ComponentId(component))
        assert since is not None
        assert abs(since - ZERO - FAULT_SECOND) <= STEP
    for component in ("catalog", "payment", "redis"):
        assert observed.since(ComponentId(component)) is None


def test_a_healthy_recording_has_no_signal() -> None:
    healthy = [row for second in range(0, FAULT_SECOND, 10) for row in order(second)]
    builder = BundleBuilder(
        metrics=series("gateway", "latency_p95_ms", steady(100, 10)), traces=healthy
    )
    assert observe(builder).abnormal == ()


def test_a_disturbance_that_healed_before_the_onset_is_left_out() -> None:
    def blip(second: int) -> float:
        return 500.0 if 200 <= second < 245 else 20.0 + second % 2

    def lasting(second: int) -> float:
        return 500.0 if second >= 225 else 20.0 + second % 2

    assert signals(quiet(metrics=series("cart", "cpu_percent", blip)), "cart") == {}
    builder = quiet(metrics=series("cart", "cpu_percent", lasting))
    assert signals(builder, "cart") == {"metric": 225}


def calls(bad: Callable[[int], bool], duration: float, status: str) -> list[Row]:
    rows: list[Row] = []
    for second in range(0, END_SECOND, 5):
        trace = trace_id(second)
        slow = (duration, status) if bad(second) else (10.0, "ok")
        rows += [
            (trace, span(1), None, "checkout", "POST /orders", at(second), 10.0, "ok"),
            (trace, span(2), span(1), "payment", "POST /payments", at(second), *slow),
        ]
    return rows


def test_failed_and_slow_calls_belong_to_the_called_service() -> None:
    failing = quiet(traces=calls(lambda s: s >= 310, 10.0, "error"))
    assert signals(failing, "payment") == {"failed_calls": 310}
    assert signals(failing, "checkout") == {}
    slow = quiet(traces=calls(lambda s: s >= 310, 90.0, "ok"))
    assert signals(slow, "payment") == {"slow_calls": 310}


def test_one_failed_call_is_noise() -> None:
    one = quiet(traces=calls(lambda s: s == 310, 10.0, "error"))
    assert signals(one, "payment") == {}


def test_a_command_belongs_to_its_store() -> None:
    rows: list[Row] = []
    for second in range(0, END_SECOND, 5):
        slow = 400.0 if second >= 305 else 2.0
        rows.append(
            (trace_id(second), span(1), None, "cart", "HSET", at(second), slow, "ok")
        )
    assert signals(quiet(traces=rows), "redis") == {"slow_calls": 305}


def test_error_logs_count_for_the_service_and_the_dependency_they_name() -> None:
    fields = {"dependency": "payment-provider", "error_type": "ReadTimeout"}
    logs: list[Row] = [
        (at(second), "payment", "ERROR", "upstream_failed", fields, None)
        for second in range(315, END_SECOND, 5)
    ]
    assert signals(quiet(logs=logs), "payment") == {"error_logs": 315}
    assert signals(quiet(logs=logs), "payment-provider") == {"error_logs": 315}
    database = {"dependency": "database"}
    logs = [(*row[:4], database, None) for row in logs]
    assert signals(quiet(logs=logs), "postgres") == {"error_logs": 315}
    info: list[Row] = [(*row[:2], "INFO", *row[3:]) for row in logs]
    assert signals(quiet(logs=info), "payment") == {}


def test_pod_trouble() -> None:
    events: list[Row] = [
        (at(5), "cart", "cart-1", "state", "Running", 1),
        (at(20), "cart", "cart-1", "event", "Unhealthy", 1),
        (at(320), "cart", "cart-1", "event", "BackOff", 2),
        (at(330), "cart", "cart-1", "event", "Unhealthy", 2),
        (at(330), "catalog", "catalog-1", "event", "Pulled", 1),
    ]
    assert signals(quiet(k8s=events), "cart") == {"pod_state": 320}
    assert signals(quiet(k8s=events), "catalog") == {}


@pytest.mark.parametrize(
    ("gone", "expected"),
    [
        (range(330, END_SECOND + STEP), {"silence": 330}),
        (range(330, 330 + 5 * STEP), {"silence": 330}),
        (range(330, 330 + 2 * STEP), {}),
        (range(60, 60 + 5 * STEP), {}),
    ],
)
def test_silence_is_a_signal(gone: range, expected: dict[str, float]) -> None:
    def value(second: int) -> float | None:
        return None if second in gone else 20.0 + second % 2

    builder = quiet(metrics=series("cart", "cpu_percent", value))
    assert signals(builder, "cart") == expected


def test_a_recording_with_almost_nothing_in_it() -> None:
    observed = observe(BundleBuilder(metrics=[(at(0), "cart", "cpu_percent", {}, 1.0)]))
    assert observed.interval > 0
    assert observed.edges == ()


def test_the_first_signal_counts() -> None:
    observed = observe(incident())
    inventory = [a for a in observed.abnormal if a.component is ComponentId.INVENTORY]
    assert {Signal.METRIC, Signal.POD_STATE} <= {item.signal for item in inventory}
    since = observed.since(ComponentId.INVENTORY)
    assert since == min(item.since for item in inventory)


def test_restored_calls_keep_their_ids_and_are_not_run_again() -> None:
    first = Toolbox(MemoryBackend(incident()))
    first.call("get_alert_context", {})
    first.call("get_service_graph", {})
    second = Toolbox(MemoryBackend(incident()))
    for evidence in first.evidence:
        second.restore(evidence)
    assert second.evidence == first.evidence
    again = second.call("get_service_graph", {})
    assert (again.evidence_id, again.repeated) == ("ev_002", True)
    assert second.call("get_db_health", {"window": WINDOW}).evidence_id == "ev_003"


def test_calls_are_restored_in_order_only() -> None:
    first = Toolbox(MemoryBackend(incident()))
    first.call("get_alert_context", {})
    first.call("get_service_graph", {})
    with pytest.raises(ValueError, match="ev_002"):
        Toolbox(MemoryBackend(incident())).restore(first.evidence[1])
