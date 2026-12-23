"""Arguments, evidence, repeated calls, limits and planted text (AGT-01 to AGT-05)."""

import json
import re
from typing import Any, cast

import pytest
from bundle_builder import BundleBuilder, Row, at
from hypothesis import given, settings
from hypothesis import strategies as st
from memory_backend import MemoryBackend
from tool_incident import WHOLE, WINDOW, incident, trace_id

from nightshift_core.components import ComponentId
from nightshift_telemetry.answer import MAX_TOKENS, estimate_tokens
from nightshift_telemetry.toolbox import TOOLS, Evidence, Toolbox

INCIDENT = MemoryBackend(incident())
VALID: dict[str, dict[str, Any]] = {
    "get_alert_context": {},
    "get_service_graph": {},
    "list_changes": {"window": WINDOW},
    "get_change_diff": {"change_id": "chg_b2"},
    "query_metric": {
        "service": "gateway",
        "metric": "error_rate",
        "window": WINDOW,
        "agg": "avg",
    },
    "compare_services": {"metric": "error_rate", "window": WINDOW},
    "search_logs": {"service": "gateway", "window": WINDOW},
    "get_log_examples": {"template_id": "request_handled", "n": 2},
    "find_traces": {"service": "gateway", "window": WINDOW, "kind": "slow"},
    "get_trace": {"trace_id": trace_id(300)},
    "get_workload_state": {"service": "gateway", "window": WINDOW},
    "get_db_health": {"window": WINDOW},
    "search_runbooks": {"query": "latency"},
}


@pytest.fixture
def toolbox() -> Toolbox:
    return Toolbox(INCIDENT)


def error(toolbox: Toolbox, tool: str, arguments: object) -> str:
    result = toolbox.call(tool, cast("dict[str, object]", arguments))
    assert result.is_error, result.content
    assert result.status is None
    assert estimate_tokens(result.content) <= 500, "errors are short"
    return str(json.loads(result.content)["error"])


def test_the_tools_are_those_of_the_prd() -> None:
    assert set(TOOLS) == set(VALID)


@pytest.mark.parametrize("tool", VALID)
def test_a_valid_call_gives_evidence(toolbox: Toolbox, tool: str) -> None:
    result = toolbox.call(tool, VALID[tool])
    assert result.evidence_id == "ev_001"
    shown = json.loads(result.content)
    assert (shown["evidence_id"], shown["status"]) == ("ev_001", result.status)
    assert shown["finding"]
    [evidence] = toolbox.evidence
    assert evidence.tool == tool
    assert toolbox.confirms(evidence)


@pytest.mark.parametrize("tool", VALID)
def test_an_identical_call_is_not_run_again(
    toolbox: Toolbox, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = toolbox.call(tool, VALID[tool])
    monkeypatch.setitem(TOOLS, tool, None)
    monkeypatch.setattr("nightshift_telemetry.toolbox._parse", lambda *_: PARSED[tool])
    again = toolbox.call(tool, VALID[tool])
    assert again.repeated
    assert again.evidence_id == first.evidence_id
    assert "wasn't run again" in again.content
    assert len(toolbox.evidence) == 1


PARSED = {
    tool: TOOLS[tool].arguments.model_validate_json(json.dumps(arguments))
    for tool, arguments in VALID.items()
}


def test_defaults_do_not_hide_a_repeated_call(toolbox: Toolbox) -> None:
    arguments = VALID["list_changes"]
    first = toolbox.call("list_changes", arguments)
    again = toolbox.call("list_changes", {"service": None, **arguments})
    assert again.repeated
    assert toolbox.call("list_changes", {**arguments, "service": "cart"}) != first


def test_changed_evidence_is_not_confirmed(toolbox: Toolbox) -> None:
    toolbox.call("search_runbooks", {"query": "latency"})
    [evidence] = toolbox.evidence
    for change in (
        {"sha256": "0" * 64},
        {"status": "anomaly"},
        {"arguments": '{"query": "errors"}'},
        {"arguments": "{"},
        {"arguments": "[]"},
        {"tool": "shell"},
    ):
        fields = json.loads(evidence.model_dump_json()) | change
        forged = Evidence.model_validate_json(json.dumps(fields))
        assert not toolbox.confirms(forged), change


@pytest.mark.parametrize(
    ("tool", "change", "hint"),
    [
        ("query_metric", {"service": "billing"}, "inventory"),
        ("query_metric", {"service": "notifier"}, "Valid: gateway, catalog"),
        ("query_metric", {"metric": "cpu"}, "cpu_percent"),
        ("query_metric", {"agg": "p99"}, "'avg', 'max', 'min' or 'sum'"),
        ("query_metric", {"metric": "x" * 65}, "metric"),
        ("search_logs", {"severity": "bad"}, "'warning'"),
        ("search_logs", {"template_id": "request_handled "}, "request_handled,"),
        ("get_log_examples", {"n": 6}, "less than or equal to 5"),
        ("get_log_examples", {"n": 0}, "greater than or equal to 1"),
        ("get_log_examples", {"n": "3"}, "valid integer"),
        ("get_log_examples", {"template_id": "unknown"}, "search_logs"),
        ("find_traces", {"kind": "all"}, "'slow' or 'error'"),
        ("get_trace", {"trace_id": "1"}, "find_traces"),
        ("get_change_diff", {"change_id": "chg_zz"}, "chg_a1, chg_b2, chg_c3"),
        ("search_runbooks", {"query": ""}, "at least 3"),
        ("search_logs", {"window": {"start": WINDOW["start"]}}, "window.end"),
        ("search_logs", {"window": "5m"}, "window"),
        ("search_logs", {"window": {**WINDOW, "end": WINDOW["start"]}}, "positive"),
        (
            "search_logs",
            {"window": {**WINDOW, "start": "2026-12-21T09:59:59Z"}},
            "between 2026-12-21T10:00:00Z and 2026-12-21T10:12:00Z",
        ),
        ("get_db_health", {"sql": "SELECT 1"}, "unknown argument. Valid: window"),
        ("get_alert_context", {"x": 1}, "Valid: none"),
    ],
)
def test_a_wrong_argument_names_what_is_valid(
    toolbox: Toolbox, tool: str, change: dict[str, object], hint: str
) -> None:
    assert hint in error(toolbox, tool, VALID[tool] | change)
    assert not toolbox.evidence


def test_an_unknown_tool_lists_the_tools(toolbox: Toolbox) -> None:
    assert "query_metric, compare_services" in error(toolbox, "kubectl", {})


@pytest.mark.parametrize(
    "arguments", [{"a": object()}, {"a": float("nan")}, {"a": "b" * 5000}, [], 7, None]
)
def test_arguments_must_be_a_small_json_object(
    toolbox: Toolbox, arguments: object
) -> None:
    assert "arguments" in error(toolbox, "search_runbooks", arguments)


@settings(max_examples=60)
@given(st.sampled_from(sorted(VALID)), st.data())
def test_any_argument_gives_a_result_or_a_short_error(
    tool: str, data: st.DataObject
) -> None:
    json_values = st.recursive(
        st.none() | st.booleans() | st.integers() | st.text(max_size=30),
        lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(), inner),
        max_leaves=5,
    )
    names = sorted(TOOLS[tool].arguments.model_fields) or ["x"]
    change = data.draw(st.dictionaries(st.sampled_from(names), json_values))
    result = Toolbox(INCIDENT).call(tool, VALID[tool] | change)
    assert estimate_tokens(result.content) <= MAX_TOKENS
    json.loads(result.content)


@settings(max_examples=60)
@given(st.integers(0, 719), st.integers(1, 720), st.sampled_from(list(ComponentId)))
def test_every_window_and_component_gives_an_honest_answer(
    begin: int, length: int, service: ComponentId
) -> None:
    end = min(720, begin + length)
    window = {"start": at(begin).isoformat(), "end": at(end).isoformat()}
    toolbox = Toolbox(INCIDENT)
    for tool, extra in (
        ("search_logs", {}),
        ("find_traces", {"kind": "slow"}),
        ("query_metric", {"metric": "latency_p95_ms", "agg": "max"}),
        ("get_workload_state", {}),
    ):
        result = toolbox.call(tool, {"service": service, "window": window, **extra})
        if service not in (*INCIDENT.services, "postgres", "redis", "payment-provider"):
            assert result.is_error
            continue
        shown = json.loads(result.content)
        count = shown.get("lines_in_window", shown.get("spans_in_window"))
        if count is None:
            count = shown.get("samples")
        if count == 0:
            assert result.status == "no_data"
        elif count is not None:
            assert result.status != "no_data"


# Size


def crowded() -> MemoryBackend:
    """More of everything than any limit allows."""
    builder = incident()
    services = [service.value for service in ComponentId]
    status = {str(code): code for code in range(100, 600)}
    builder.metrics += [
        (at(second), "gateway", f"metric {n}", {"http.response.status_code": code}, n)
        for n in range(150)
        for second, code in ((0, "200"), (400, "500"))
    ]
    builder.metrics += [
        (at(30), "gateway", "error_rate", {"http.response.status_code": code}, 1.0)
        for code in status
    ]
    builder.changes = [
        (at(n), "deploy", "gateway", "ci", "; ".join(["version: 1.2 -> 1.3"] * 200),
         f"chg_{n}")
        for n in range(300)
    ]  # fmt: skip
    builder.k8s = [
        (at(n % 700), "gateway", f"pod-{n}", "event", "BackOff", 1) for n in range(300)
    ]
    builder.logs += [
        (at(320), "gateway", f"level{n}", "request_handled", {"user_agent": "x"}, None)
        for n in range(300)
    ]
    builder.traces += [
        (trace_id(300), f"{n:016x}", f"{n // 2:016x}", services[n % 10], "GET",
         at(300), 5.0, "ok")
        for n in range(10, 2000)
    ]  # fmt: skip
    builder.traces += [
        (trace_id(10_000 + n), "a" * 16, None, "gateway", "GET", at(310), 5e3, "error")
        for n in range(200)
    ]
    return MemoryBackend(builder)


CROWDED = crowded()


@pytest.mark.parametrize("tool", [t for t in VALID if t != "search_runbooks"])
def test_a_crowded_incident_still_fits(tool: str) -> None:
    toolbox = Toolbox(CROWDED)
    arguments = VALID[tool] | ({"window": WHOLE} if "window" in VALID[tool] else {})
    if tool == "get_change_diff":
        arguments = {"change_id": "chg_7"}
    result = toolbox.call(tool, arguments)
    assert not result.is_error, result.content
    assert estimate_tokens(result.content) <= MAX_TOKENS
    assert result.cut == ("cut_short" in json.loads(result.content))
    if tool in {
        "get_alert_context", "get_service_graph", "list_changes", "get_change_diff",
        "query_metric", "search_logs", "find_traces", "get_trace", "get_workload_state",
    }:  # fmt: skip
        assert result.cut


# Hostile numbers and shapes


@pytest.mark.parametrize("value", [1e308, -1e308, float("inf"), float("nan"), 5e-324])
def test_extreme_metric_values_give_valid_json(value: float) -> None:
    rows: list[Row] = [
        (at(second), "gateway", "orders", {"result": result}, value)
        for second in range(0, 720, 15)
        for result in ("ok", "error")
    ]
    toolbox = Toolbox(MemoryBackend(BundleBuilder(metrics=rows)))
    for agg in ("avg", "sum", "min", "max"):
        arguments = VALID["query_metric"] | {"metric": "orders", "agg": agg}
        result = toolbox.call("query_metric", arguments)
        assert not re.search(r"NaN|Infinity", result.content)
        assert result.status in {"no_data", "no_anomaly"}


def test_a_trace_with_a_loop_ends() -> None:
    rows: list[Row] = [
        ("t", "a", "b", "cart", "GET", at(1), 5.0, "ok"),
        ("t", "b", "a", "cart", "GET", at(1), 5.0, "ok"),
        ("t", "c", "c", "cart", "GET", at(1), 5.0, "ok"),
        ("t", "c", "gone", "cart", "GET", at(1), 5.0, "ok"),
    ]
    builder = BundleBuilder(services=["cart"], traces=rows)
    toolbox = Toolbox(MemoryBackend(builder))
    arguments = {"service": "cart", "window": WHOLE, "kind": "slow"}
    found = json.loads(toolbox.call("find_traces", arguments).content)
    result = toolbox.call("get_trace", {"trace_id": found["rows"][0]["trace_id"]})
    shown = json.loads(result.content)
    assert (shown["spans"], shown["spans_with_a_lost_parent"]) == (4, 1)


# What tools never take or give


def test_no_tool_takes_a_query_a_url_or_a_path() -> None:
    names = {name for tool in TOOLS.values() for name in tool.arguments.model_fields}
    assert names == {
        "agg", "change_id", "kind", "metric", "n", "query", "service", "severity",
        "template_id", "trace_id", "window",
    }  # fmt: skip


def test_no_tool_returns_a_query_a_url_or_a_file_path() -> None:
    toolbox = Toolbox(INCIDENT)
    text = "".join(toolbox.call(t, a).content for t, a in VALID.items())
    assert "://" not in text
    assert not re.search(r"SELECT .* FROM|rate\(|\{\w+=|\.(md|json|yaml|parquet)", text)
