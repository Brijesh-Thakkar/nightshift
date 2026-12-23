"""Every claim is checked against the telemetry, without an LLM (PRD 6.1, step 4)."""

from collections.abc import Iterable
from typing import Any

import pytest
from bundle_builder import BundleBuilder, at, series, steady, step
from memory_backend import MemoryBackend
from tool_incident import BEFORE, SERVICES, WINDOW, incident

from nightshift_agent.submission import read_diagnosis
from nightshift_agent.verifier import verify
from nightshift_core.diagnosis import Diagnosis
from nightshift_telemetry.toolbox import Toolbox

LATENCY = {"metric": "latency_p95_ms", "agg": "avg", "window": WINDOW}


def toolbox(builder: BundleBuilder | None = None) -> Toolbox:
    """ev_001 is an anomaly, ev_002 is normal, ev_003 has no data, ev_004 is info."""
    box = Toolbox(MemoryBackend(builder or incident()))
    box.call("query_metric", {"service": "inventory", **LATENCY})
    box.call("query_metric", {"service": "catalog", **LATENCY})
    box.call("query_metric", {"service": "cart", **LATENCY})
    box.call("get_alert_context", {})
    return box


def cause(component: str = "inventory", **changes: object) -> dict[str, Any]:
    return {
        "component_id": component,
        "component_kind": "service",
        "fault_type": "config",
        "mechanism": "x",
        "onset": "2026-12-21T10:05:00Z",
        "confidence": 0.8,
        "evidence_ids": ["ev_001"],
        **changes,
    }


def edge(source: str, target: str, relation: str = "calls") -> dict[str, Any]:
    return {
        "from": source,
        "to": target,
        "relation": relation,
        "evidence_ids": ["ev_001"],
    }


PATH = [edge("inventory", "checkout"), edge("checkout", "gateway")]


def fault(
    causes: Iterable[dict[str, Any]] = (cause(),),
    path: Iterable[dict[str, Any]] = PATH,
    rejected: Iterable[dict[str, Any]] = (),
) -> Diagnosis:
    return read_diagnosis(
        {
            "verdict": "fault",
            "root_causes": list(causes),
            "propagation": list(path),
            "rejected_hypotheses": list(rejected),
            "proposed_actions": [],
            "unknowns": [],
        }
    )


def rejection(*evidence: str, component: str = "catalog") -> dict[str, Any]:
    return {
        "component_id": component,
        "reason": "It was normal.",
        "evidence_ids": list(evidence),
    }


def other(
    verdict: str, *rejected: dict[str, Any], unknowns: Iterable[str] = ()
) -> Diagnosis:
    return read_diagnosis(
        {
            "verdict": verdict,
            "root_causes": [],
            "propagation": [],
            "rejected_hypotheses": list(rejected),
            "proposed_actions": [],
            "unknowns": list(unknowns),
        }
    )


def reasons(diagnosis: Diagnosis, builder: BundleBuilder | None = None) -> str:
    return " | ".join(verify(diagnosis, toolbox(builder)))


def test_a_correct_diagnosis_passes() -> None:
    assert verify(fault(), toolbox()) == ()


# Evidence


def test_an_invented_evidence_id_is_refused_wherever_it_is_cited() -> None:
    for diagnosis in (
        fault([cause(evidence_ids=["ev_001", "ev_099"])]),
        fault(path=[{**PATH[0], "evidence_ids": ["ev_099"]}, PATH[1]]),
        fault(rejected=[rejection("ev_099")]),
        other("no_fault", rejection("ev_002", "ev_099")),
        other("insufficient_evidence", rejection("ev_099"), unknowns=["x"]),
    ):
        assert "ev_099 doesn't exist" in reasons(diagnosis)


def test_a_result_that_changes_when_it_is_run_again_is_refused() -> None:
    box = toolbox()
    first = box.evidence[0]
    changed = first.model_copy(update={"sha256": "0" * 64})
    box._calls[first.tool, first.arguments] = changed
    assert verify(fault(), box) == (
        "ev_001 gave another result when its query was run again.",
    )


def test_a_cause_needs_evidence() -> None:
    assert "inventory: cite at least one result" in reasons(
        fault([cause(evidence_ids=[])])
    )


# Edges


def test_an_edge_that_was_never_seen_is_refused() -> None:
    path = [edge("inventory", "gateway")]
    text = reasons(fault(path=path))
    assert "inventory to gateway: no call between them was seen" in text


def test_a_problem_may_also_spread_with_the_calls() -> None:
    """A caller can overload what it calls, so both directions exist in the graph."""
    path = [edge("gateway", "checkout"), *PATH]
    assert reasons(fault([cause("gateway"), cause()], path)) == ""


def quiet_stores() -> BundleBuilder:
    """An incident whose traces are lost, and where Redis is named in errors."""
    builder = incident()
    builder.traces = []
    builder.logs += [
        (at(second), "cart", "ERROR", "upstream_failed", {"dependency": name}, None)
        for second in range(300, 700, 5)
        for name in ("redis", "database", "payment-provider")
    ]
    builder.metrics += series(
        "notifier", "queue_lag", step(steady(1), steady(400), second=300)
    )
    return builder


@pytest.mark.parametrize(
    ("store", "user", "relation", "known"),
    [
        ("redis", "cart", "reads", True),
        ("redis", "notifier", "consumes", True),
        ("postgres", "inventory", "writes", True),
        ("postgres", "inventory", "calls", True),
        ("postgres", "gateway", "reads", False),
        ("payment-provider", "inventory", "calls", False),
    ],
)
def test_a_known_dependency_needs_no_trace(
    store: str, user: str, relation: str, known: bool
) -> None:
    text = reasons(fault([cause(store)], [edge(store, user, relation)]), quiet_stores())
    assert ("no call between them was seen" not in text) is known


@pytest.mark.parametrize("relation", ["reads", "writes"])
def test_reading_and_writing_need_a_store(relation: str) -> None:
    text = reasons(fault(path=[edge("inventory", "checkout", relation), PATH[1]]))
    assert f"inventory to checkout: {relation} needs postgres or redis" in text


def test_consuming_needs_the_queue() -> None:
    text = reasons(fault(path=[edge("inventory", "checkout", "consumes"), PATH[1]]))
    assert "consumes needs redis" in text


@pytest.mark.parametrize("relation", ["runs_on", "configured_by"])
def test_a_node_or_a_change_is_not_a_component(relation: str) -> None:
    text = reasons(fault(path=[edge("inventory", "checkout", relation), PATH[1]]))
    assert f"{relation} can't link two components" in text


# Abnormal ends, and their order


def test_both_ends_must_have_been_abnormal() -> None:
    builder = incident()
    catalog = [edge("catalog", "gateway")]
    builder.traces += [
        ("aa" * 16, "a1", None, "gateway", "GET /products", at(100), 5.0, "ok"),
        ("aa" * 16, "a2", "a1", "catalog", "GET /products", at(100), 4.0, "ok"),
    ]
    text = reasons(fault([cause("catalog")], catalog), builder)
    assert "catalog: nothing abnormal was measured" in text
    assert "gateway: nothing" not in text


def test_a_reversed_path_is_refused() -> None:
    path = [edge("gateway", "checkout"), edge("checkout", "inventory")]
    for blamed in ("gateway", "inventory"):
        text = reasons(fault([cause(blamed)], path))
        assert "inventory: no path leads from it to gateway" in text


def test_a_path_must_start_at_a_root_cause() -> None:
    text = reasons(fault([cause("gateway")]))
    assert text == (
        "inventory: it is in the path, but no root cause leads to it."
        " | checkout: it is in the path, but no root cause leads to it."
    )


def late(second: int) -> BundleBuilder:
    """Inventory starts to fail at `second`, and its callers at 300."""
    builder = incident()
    builder.metrics = [
        *series("inventory", "latency_p95_ms", step(steady(20), steady(900), second)),
        *series("checkout", "latency_p95_ms", step(steady(60, 3), steady(950))),
        *series("gateway", "latency_p95_ms", step(steady(100, 10), steady(990))),
        *series("catalog", "latency_p95_ms", steady(30)),
    ]
    builder.traces = [
        (*row[:6], 10.0, "ok") if row[3] == "inventory" else row
        for row in builder.traces
    ]
    builder.logs, builder.k8s = [], []
    return builder


def test_a_cause_that_starts_after_its_effect_is_refused() -> None:
    late_onset = "2026-12-21T10:06:00Z"
    text = reasons(fault([cause(onset=late_onset)]), late(360))
    assert (
        "inventory to checkout: inventory became abnormal 60 s after checkout" in text
    )


def test_one_scrape_interval_is_allowed() -> None:
    assert "after checkout" not in reasons(fault(), late(315))
    assert "after checkout" in reasons(fault(), late(330))


# The path


def test_the_path_must_end_at_the_alerting_service() -> None:
    text = reasons(fault(path=PATH[:1]))
    assert "inventory: no path leads from it to gateway, which raised the alert" in text


def test_every_cause_needs_a_path() -> None:
    text = reasons(fault([cause(), cause("postgres", component_kind="database")]))
    assert "postgres: no path leads from it to gateway" in text
    assert "inventory: no path" not in text
    assert "checkout: no path leads from it" in reasons(fault(path=PATH[:1]))


def test_the_alerting_service_itself_needs_no_path() -> None:
    assert reasons(fault([cause("gateway")], [])) == ""


def test_a_path_with_a_circle_ends() -> None:
    circle = [PATH[0], edge("checkout", "inventory")]
    assert "no path leads from it" in reasons(fault(path=circle))


# The onset that was claimed


def test_the_claimed_onset_must_fit_what_was_measured() -> None:
    text = reasons(fault([cause(onset="2026-12-21T10:09:00Z")]))
    assert "inventory: the claimed onset is after" in text
    text = reasons(fault([cause(onset="2026-12-21T09:00:00Z")]))
    assert "inventory: the claimed onset is before the recording" in text


# No fault


def test_no_fault_needs_a_normal_result_and_no_failure() -> None:
    metrics = series("gateway", "latency_p95_ms", step(steady(100, 10), steady(130)))
    metrics += series("catalog", "latency_p95_ms", steady(30))
    calm = BundleBuilder(services=SERVICES, metrics=metrics)
    assert reasons(other("no_fault", rejection("ev_002")), calm) == ""
    text = reasons(other("no_fault", rejection("ev_002")))
    assert "something failed: " in text
    assert "inventory (error_logs, failed_calls, pod_state)" in text


@pytest.mark.parametrize("cited", [["ev_001"], ["ev_003"], ["ev_004"], []])
def test_no_fault_must_cite_a_normal_result(cited: list[str]) -> None:
    text = reasons(other("no_fault", rejection(*cited)))
    assert "cite at least one result with the status no_anomaly" in text


def test_a_normal_result_from_before_the_onset_shows_nothing() -> None:
    box = toolbox()
    box.call("query_metric", {"service": "catalog", **LATENCY, "window": BEFORE})
    found = verify(other("no_fault", rejection("ev_005")), box)
    assert any("no_anomaly" in reason for reason in found)


# Insufficient evidence


def test_insufficient_evidence_must_say_what_is_missing() -> None:
    assert reasons(other("insufficient_evidence", unknowns=["No traces."])) == ""
    text = reasons(other("insufficient_evidence"))
    assert "say in unknowns what is missing" in text


def test_reasons_are_short_and_not_repeated() -> None:
    found = verify(
        fault([cause(evidence_ids=["ev_099"])], [edge("catalog", "redis")] * 9),
        toolbox(),
    )
    assert len(set(found)) == len(found)
    assert all(len(reason) <= 200 for reason in found)
