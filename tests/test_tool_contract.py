"""The contract that every backend must pass: same incident, same answers (AGT-06).

To add a backend, add it to BACKENDS. Numbers may differ by TOLERANCE, because a live
system can store them with less precision. Times may differ by one scrape interval.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from bundle_builder import STEP, BundleBuilder, Row, at, series
from memory_backend import MemoryBackend
from tool_incident import BEFORE, WHOLE, WINDOW, incident, span, trace_id

from nightshift_telemetry.sanitizer import PLACEHOLDER
from nightshift_telemetry.toolbox import TOOLS, Toolbox, open_replay

TOLERANCE = 0.02

type Opener = Callable[[BundleBuilder, Path], AbstractContextManager[Toolbox]]


@contextmanager
def replay(builder: BundleBuilder, folder: Path) -> Iterator[Toolbox]:
    with open_replay(builder.write(folder)) as toolbox:
        yield toolbox


@contextmanager
def memory(builder: BundleBuilder, folder: Path) -> Iterator[Toolbox]:
    yield Toolbox(MemoryBackend(builder))


BACKENDS: dict[str, Opener] = {"replay": replay, "memory": memory}


@pytest.fixture(scope="module", params=BACKENDS)
def opener(request: pytest.FixtureRequest) -> Opener:
    return BACKENDS[request.param]


@pytest.fixture(scope="module")
def toolbox(opener: Opener, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with opener(incident(), tmp_path_factory.mktemp("bundle")) as opened:
        yield opened


@pytest.fixture(scope="module")
def empty(opener: Opener, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with opener(BundleBuilder(), tmp_path_factory.mktemp("bundle")) as opened:
        yield opened


def ask(toolbox: Toolbox, tool: str, **arguments: object) -> dict[str, Any]:
    result = toolbox.call(tool, arguments)
    if result.repeated:  # Another test asked the same, so take a fresh toolbox.
        toolbox._calls.clear()
        result = toolbox.call(tool, arguments)
    assert not result.is_error, result.content
    shown: dict[str, Any] = json.loads(result.content)
    return shown


def near(value: float) -> object:
    return pytest.approx(value, rel=TOLERANCE)


def close(clock: str, second: int) -> bool:
    time = datetime.strptime(clock[-9:].strip("TZ"), "%H:%M:%S").time()
    shown = time.hour * 3600 + time.minute * 60 + time.second
    return abs(shown - (10 * 3600 + second)) <= STEP


def test_get_alert_context(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_alert_context")
    assert shown["status"] == "info"
    assert shown["alert"]["service"] == "gateway"
    assert shown["alert"]["observed"] == near(91.5)
    assert close(shown["estimated_onset"], 300)
    assert shown["services_without"] == {
        "metrics": [],
        "logs": ["catalog", "cart", "payment"],
        "traces": ["catalog", "cart", "payment"],
    }
    reported = {row["metric"]: row["reported_by"] for row in shown["rows"]}
    assert reported["error_rate"] == ["gateway"]


def test_get_service_graph(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_service_graph")
    edges = {(row["from"], row["to"]): row for row in shown["rows"]}
    assert set(edges) == {
        ("gateway", "checkout"),
        ("checkout", "inventory"),
        ("checkout", "redis"),
        ("inventory", "postgres"),
    }
    failing = edges["checkout", "inventory"]
    assert failing["error_percent"] == [0, 100]
    assert failing["p95_ms"] == [near(10), near(900)]
    assert failing["calls_per_min"] == [near(6), near(6)]
    assert edges["inventory", "postgres"]["error_percent"] == [0, 0]
    assert shown["spans_with_a_lost_parent"] == 0


def test_list_changes(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "list_changes", window=WHOLE)
    assert [row["change_id"] for row in shown["rows"]] == ["chg_a1", "chg_b2", "chg_c3"]
    assert shown["rows"][1]["minutes_before_alert"] == near(2.167)
    shown = ask(toolbox, "list_changes", window=WHOLE, service="inventory")
    assert [row["kind"] for row in shown["rows"]] == ["config"]
    shown = ask(toolbox, "list_changes", window=WHOLE, service="cart")
    assert (shown["status"], shown["changes_in_window"]) == ("no_anomaly", 3)


def test_a_flag_change_is_found_through_its_service(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "list_changes", window=WHOLE, service="payment")
    rows = [(row["change_id"], row["target"], row["service"]) for row in shown["rows"]]
    assert rows == [("chg_c3", "payment_fallback", "payment")]


def test_list_changes_says_what_its_filters_hide(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "list_changes", window=WHOLE, service="cart")
    assert (shown["hidden_by_service"], shown["hidden_by_window"]) == (3, 0)
    assert "3 other changes" in shown["finding"]
    shown = ask(toolbox, "list_changes", window=BEFORE, service="inventory")
    hidden = shown["hidden_by_service"] + shown["hidden_by_window"]
    assert hidden + len(shown.get("rows", [])) == shown["changes_in_recording"]
    assert f"{hidden} other change" in shown["finding"]
    shown = ask(toolbox, "list_changes", window=WHOLE)
    assert (shown["hidden_by_service"], shown["hidden_by_window"]) == (0, 0)
    assert "other change" not in shown["finding"]


def test_get_change_diff(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_change_diff", change_id="chg_b2")
    assert shown["rows"] == [{"setting": "pool_size", "old": "10", "new": "4"}]
    assert shown["has_hidden_text"] is False
    shown = ask(toolbox, "get_change_diff", change_id="chg_c3")
    assert shown["status"] == "no_data"
    assert shown["has_hidden_text"] is True
    assert "phone" not in str(shown)


def query(
    toolbox: Toolbox, service: str, metric: str, **more: object
) -> dict[str, Any]:
    arguments = {"window": WINDOW, "agg": "avg", **more}
    return ask(toolbox, "query_metric", service=service, metric=metric, **arguments)


def test_query_metric_sees_a_change(toolbox: Toolbox) -> None:
    shown = query(toolbox, "inventory", "latency_p95_ms")
    assert shown["status"] == "anomaly"
    assert shown["baseline_median"] == near(20)
    assert shown["window_median"] == near(900)
    assert shown["change_iqrs"] == near(440.5)
    assert close(shown["first_abnormal"], 300)
    assert len(shown["sparkline"]) == 20


def test_query_metric_sees_a_normal_metric(toolbox: Toolbox) -> None:
    shown = query(toolbox, "catalog", "latency_p95_ms")
    assert shown["status"] == "no_anomaly"
    shown = query(toolbox, "gateway", "error_rate", window=BEFORE)
    assert shown["status"] == "no_anomaly"
    assert set(shown["sparkline"]) <= set("0123456789.")


def test_query_metric_splits_labels(toolbox: Toolbox) -> None:
    metric = "db.client.connection.count"
    shown = query(toolbox, "inventory", metric, agg="sum")
    assert (shown["baseline_median"], shown["window_max"]) == (near(10), near(4))
    assert [row["labels"]["state"] for row in shown["rows"]] == ["idle", "used"]
    assert query(toolbox, "inventory", metric, agg="max")["window_max"] == near(4)
    assert query(toolbox, "inventory", metric, agg="min")["window_max"] == near(0)


def test_silence_is_not_health(toolbox: Toolbox) -> None:
    """Cart's metric stops at 200 seconds. That must never look normal."""
    shown = query(toolbox, "cart", "cpu_percent")
    assert shown["status"] == "no_data"
    assert close(shown["last_sample_before"], 195)
    shown = query(toolbox, "cart", "cpu_percent", window=WHOLE)
    assert shown["status"] == "inconclusive"
    assert shown["missing_samples"] > 30
    shown = query(toolbox, "catalog", "error_rate")
    assert (shown["status"], shown["reported_by"]) == ("no_data", ["gateway"])


def test_compare_services(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "compare_services", metric="latency_p95_ms", window=WINDOW)
    assert shown["status"] == "anomaly"
    assert [row["service"] for row in shown["rows"]][-1] == "catalog"
    assert "cart" in shown["never_reported_by"]
    shown = ask(toolbox, "compare_services", metric="cpu_percent", window=WINDOW)
    assert shown["status"] == "inconclusive", "one is normal and one is silent"


def test_search_logs(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "search_logs", service="inventory", window=WINDOW)
    assert shown["status"] == "anomaly"
    rows = {row["template_id"]: row for row in shown["rows"]}
    assert rows["database_failed"]["trend"] == "new"
    assert rows["database_failed"]["count"] == 84
    assert close(rows["database_failed"]["first"], 301)
    assert rows["request_handled"]["trend"] == "steady"
    assert set(rows["unknown"]) == {
        "template_id", "severity", "count", "first", "exception",
    }  # fmt: skip
    assert rows["unknown"]["exception"] == "KeyError"


def test_search_logs_filters(toolbox: Toolbox) -> None:
    shown = ask(
        toolbox,
        "search_logs",
        service="gateway",
        window=WINDOW,
        severity="error",
    )
    assert shown["status"] == "no_anomaly"
    shown = ask(
        toolbox,
        "search_logs",
        service="inventory",
        window=WINDOW,
        template_id="unknown",
    )
    assert len(shown["rows"]) == 1
    shown = ask(toolbox, "search_logs", service="cart", window=WINDOW)
    assert shown["status"] == "no_data"


def test_get_log_examples(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_log_examples", template_id="request_handled", n=2)
    assert len(shown["rows"]) == 2
    first = shown["rows"][0]
    assert close(first["time"], 300)
    assert PLACEHOLDER.fullmatch(first["fields"]["user_agent"])
    assert first["fields"]["status"] == "201"
    shown = ask(toolbox, "get_log_examples", template_id="setup_done")
    assert shown["status"] == "no_anomaly"


def test_find_traces(toolbox: Toolbox) -> None:
    common = {"service": "checkout", "window": WINDOW}
    shown = ask(toolbox, "find_traces", kind="slow", **common)
    assert shown["status"] == "anomaly"
    assert shown["p95_ms_in_window"] == near(920)
    shown = ask(toolbox, "find_traces", kind="error", **common)
    assert shown["status"] == "anomaly"
    assert shown["matching_traces"] == 42
    assert shown["rows"][0]["root"] == "gateway POST /api/orders"
    quiet = {"service": "checkout", "window": BEFORE}
    assert ask(toolbox, "find_traces", kind="error", **quiet)["status"] == "no_anomaly"
    assert ask(toolbox, "find_traces", kind="slow", **quiet)["status"] == "no_anomaly"
    shown = ask(toolbox, "find_traces", kind="slow", service="cart", window=WINDOW)
    assert shown["status"] == "no_data"


def test_get_trace(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_trace", trace_id=trace_id(300))
    path = [row["service"] for row in shown["rows"] if row["critical"]]
    assert sorted(path) == ["checkout", "gateway", "inventory", "inventory"]
    rows = {row["n"]: row for row in shown["rows"]}
    assert len(rows) == 5
    update = next(row for row in shown["rows"] if row["operation"] == "UPDATE")
    assert update["self_ms"] == near(895)
    assert rows[update["parent"]]["operation"] == "PUT /reservations/{reservation_id}"


def test_get_workload_state(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_workload_state", service="inventory", window=WINDOW)
    assert shown["status"] == "anomaly"
    assert [row["reason"] for row in shown["rows"]] == ["Unhealthy", "Running"]
    assert [row["count_in_window"] for row in shown["rows"]] == [3, 0]
    assert shown["not_recorded"] == ["limit", "probe"]
    shown = ask(toolbox, "get_workload_state", service="gateway", window=WINDOW)
    assert shown["status"] == "no_anomaly", "its last state still holds"
    for service in ("payment", "checkout"):
        shown = ask(toolbox, "get_workload_state", service=service, window=BEFORE)
        assert shown["status"] == "no_data"


def test_get_db_health(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "get_db_health", window=WINDOW)
    assert shown["status"] == "anomaly"
    commands = [row for row in shown["rows"] if "command" in row]
    assert [(row["service"], row["command"]) for row in commands] == [
        ("inventory", "UPDATE")
    ]
    assert commands[0]["p95_ms_before_onset"] == near(5)
    assert "locks" in shown["not_recorded"]


def test_a_message_can_become_more_frequent(opener: Opener, tmp_path: Path) -> None:
    builder = incident()
    builder.logs += [
        (at(second), "gateway", "WARNING", "not_ready", {"dependency": "redis"}, None)
        for second in (20, 200, *range(310, 400, 10))
    ]
    with opener(builder, tmp_path) as opened:
        shown = ask(opened, "search_logs", service="gateway", window=WINDOW)
    assert shown["rows"][0]["template_id"] == "not_ready"
    assert shown["rows"][0]["trend"] == "rising"
    assert shown["status"] == "anomaly"


def test_a_late_start_leaves_nothing_to_compare_with(
    opener: Opener, tmp_path: Path
) -> None:
    builder = incident()
    late: list[Row] = [
        (at(s), "cart", "INFO", "request_handled", {}, None) for s in range(310, 400)
    ]
    builder.logs += late
    builder.traces += [
        (trace_id(second), span(99), None, "cart", "SELECT", at(second), 9.0, "error")
        for second in range(310, 400)
    ]
    with opener(builder, tmp_path) as opened:
        shown = ask(opened, "search_logs", service="cart", window=WINDOW)
        assert shown["status"] == "inconclusive"
        for kind in ("slow", "error"):
            shown = ask(opened, "find_traces", service="cart", window=WINDOW, kind=kind)
            assert shown["status"] == "inconclusive"
        commands = ask(opened, "get_db_health", window=WINDOW)["rows"]
        row = next(row for row in commands if row["service"] == "cart")
        assert row["status"] == "inconclusive"
        commands = ask(opened, "get_db_health", window=BEFORE)["rows"]
        row = next(row for row in commands if row["service"] == "cart")
        assert row["status"] == "no_data"


def test_an_old_pod_event_is_not_shown_as_current(
    opener: Opener, tmp_path: Path
) -> None:
    builder = incident()
    builder.k8s += [
        (at(8), "inventory", "inventory-1", "event", "BackOff", 1),
        (at(8), "payment", "payment-1", "event", "BackOff", 1),
    ]
    with opener(builder, tmp_path) as opened:
        late = {"start": "2026-12-21T10:08:00Z", "end": "2026-12-21T10:12:00Z"}
        shown = ask(opened, "get_workload_state", service="inventory", window=late)
        assert [row["reason"] for row in shown["rows"]] == ["Running"]
        shown = ask(opened, "get_workload_state", service="payment", window=late)
        assert shown["status"] == "no_data"


def test_search_runbooks(toolbox: Toolbox) -> None:
    shown = ask(toolbox, "search_runbooks", query="database connections waiting")
    assert shown["rows"][0]["runbook"] == "Checking the database"
    assert "runbooks" in ask(toolbox, "search_runbooks", query="zebra")


NOTHING: dict[str, dict[str, object]] = {
    "get_service_graph": {},
    "list_changes": {"window": WINDOW},
    "search_logs": {"service": "cart", "window": WINDOW},
    "get_log_examples": {"template_id": "request_handled"},
    "find_traces": {"service": "cart", "window": WINDOW, "kind": "slow"},
    "get_workload_state": {"service": "cart", "window": WINDOW},
    "get_db_health": {"window": WINDOW},
}


@pytest.mark.parametrize("tool", NOTHING)
def test_an_empty_recording_is_never_called_normal(empty: Toolbox, tool: str) -> None:
    arguments = dict(NOTHING[tool])
    if "service" in arguments:
        arguments["service"] = "gateway"  # One of the default bundle's services.
    shown = ask(empty, tool, **arguments)
    assert shown["status"] == "no_data"


def test_triage(toolbox: Toolbox) -> None:
    result = toolbox.triage()
    assert result.ranking_label == "statistical hint, often wrong"
    assert abs(result.onset - at(300).timestamp()) <= STEP
    assert result.onset_found
    assert result.ranking[0].component in {"inventory", "gateway", "checkout"}
    assert len(result.edges) == 4


def test_evidence_can_be_run_again_on_a_fresh_toolbox(
    opener: Opener, tmp_path: Path
) -> None:
    """The verifier does this later, maybe in another process."""
    with opener(incident(), tmp_path / "a") as first:
        first.call("get_alert_context", {})
        first.call("get_log_examples", {"template_id": "request_handled"})
        first.call("search_logs", {"service": "inventory", "window": WINDOW})
        evidence = first.evidence
    changed = incident()
    changed.logs = changed.logs[:-3]
    with opener(incident(), tmp_path / "b") as same:
        assert [same.confirms(item) for item in evidence] == [True, True, True]
    with opener(changed, tmp_path / "c") as other:
        assert not other.confirms(evidence[2])


def test_recovery_data_cannot_be_reached(toolbox: Toolbox) -> None:
    late = {"start": "2026-12-21T10:05:00Z", "end": "2026-12-21T10:13:30Z"}
    arguments = {"service": "gateway", "metric": "error_rate", "agg": "max"}
    result = toolbox.call("query_metric", {**arguments, "window": late})
    assert result.is_error
    assert "10:12:00" in result.content
    assert "777" not in str(query(toolbox, "gateway", "error_rate", window=WHOLE))


def test_every_tool_has_a_contract_test() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    for tool in TOOLS:
        assert f"def test_{tool}(" in source or f"def test_{tool}_" in source


def test_too_few_samples_before_the_onset_are_inconclusive(
    opener: Opener, tmp_path: Path
) -> None:
    """Without an alerting metric, the onset is a minute before the alert."""
    rows = series("cart", "orders", lambda second: 5.0 if second >= 345 else None)
    with opener(BundleBuilder(services=["cart"], metrics=rows), tmp_path) as opened:
        shown = query(opened, "cart", "orders")
    assert shown["status"] == "inconclusive"
    assert "baseline_median" not in shown
