"""What the recorder makes of the answers of Prometheus, Loki and Jaeger.

The answers have the shape that the real programs gave on a laptop, in the versions that
the lab pins.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from changes import Change, Kind, Role
from nightshift_recorder import export
from nightshift_recorder.export import (
    PodNames,
    RecordError,
    Tables,
    TraceReader,
    check_names,
    missing_metrics,
    read_changes,
    read_events,
    read_logs,
    read_metrics,
    read_states,
)
from nightshift_recorder.metrics import METRICS
from nightshift_telemetry.schema import SCHEMA, Section

MANIFESTS = Path(__file__).resolve().parent.parent / "lab" / "deploy" / "manifests"
ATTRIBUTES = re.compile(r"name: OTEL_RESOURCE_ATTRIBUTES\n\s+value: (\S+)")
START = 1_766_570_000.0
END = START + 60


@dataclass
class Reply:
    status: int
    body: object

    def json(self) -> Any:  # noqa: ANN401
        return self.body


@dataclass
class Store:
    """Answers every request with what the test says."""

    answer: Callable[[str, dict[str, str]], object]

    def get(self, path: str, **query: str | int) -> Any:  # noqa: ANN401
        return self.answer(path, {key: str(value) for key, value in query.items()})

    def request(self, method: str, path: str) -> Reply:
        address = urlsplit(path)
        query = {key: values[0] for key, values in parse_qs(address.query).items()}
        body = self.answer(address.path, query)
        return Reply(404 if body is None else 200, body)


def matrix(*series: tuple[dict[str, str], list[tuple[float, str]]]) -> object:
    return {"data": {"result": [{"metric": m, "values": v} for m, v in series]}}


def streams(*lines: tuple[float, dict[str, str]]) -> object:
    return {
        "data": {
            "result": [
                {"stream": labels, "values": [[str(int(time * 1e9)), "text"]]}
                for time, labels in lines
            ]
        }
    }


# Metrics


def test_the_agent_knows_every_metric_and_label() -> None:
    labels = SCHEMA.sections[Section.METRIC_LABELS]
    assert len({metric.name for metric in METRICS}) == len(METRICS)
    for metric in METRICS:
        assert metric.name in SCHEMA.metrics
        assert {*metric.labels.values(), *metric.fixed} <= set(labels)


def test_metrics_get_their_own_names_and_lose_what_is_no_number() -> None:
    def answer(path: str, query: dict[str, str]) -> object:
        if "http_route" not in query["query"] or "bucket" in query["query"]:
            return matrix()
        labels = {"service_name": "cart", "http_route": "/carts/{cart_id}",
                  "http_response_status_code": "200"}  # fmt: skip
        other = {"service_name": "k6"}
        return matrix((labels, [(START, "4.5"), (START + 10, "NaN")]),
                      (other, [(START, "1")]))  # fmt: skip

    [row] = read_metrics(Store(answer), START, END)
    assert row["metric"] == "http.server.requests" and row["value"] == 4.5
    assert row["labels"] == {
        "http.route": "/carts/{cart_id}", "http.response.status_code": "200",
    }  # fmt: skip
    assert "orders" in missing_metrics([row])
    assert "http.server.requests" not in missing_metrics([row])


def test_a_label_without_a_name_is_kept_for_the_report() -> None:
    answer = matrix(({"service_name": "cart", "pod": "x"}, [(START, "1")]))
    rows = read_metrics(Store(lambda *_: answer), START, END, METRICS[:1])
    with pytest.raises(RecordError, match="metric label: pod"):
        check_names(Tables(metrics=rows))


def test_a_deleted_pod_is_forgotten_after_half_a_minute() -> None:
    """Prometheus shows the last value for five minutes. After each new version, the
    limits and connections of two pods would be added up for that long."""
    asked = []

    def answer(_: str, query: dict[str, str]) -> object:
        asked.append(query.get("lookback_delta"))
        return matrix()

    read_metrics(Store(answer), START, END)
    read_states(Store(answer), START, END, PodNames())
    assert set(asked) == {"30"}


def test_nothing_from_inside_the_payment_company_is_read() -> None:
    inside = [m for m in METRICS if "container_" in m.query or "k8s_" in m.query]
    assert len(inside) >= 7
    for metric in inside:
        assert 'service_name!="payment-provider"' in metric.query


# Logs


def line(**more: str) -> dict[str, str]:
    return {
        "service_name": "gateway",
        "event": "request_handled",
        "severity_text": "INFO",
        "trace_id": "ab" * 16,
        "span_id": "cd" * 8,
        "scope_name": "shop",
        "status": "200",
        **more,
    }


def test_a_log_line_keeps_its_fields_and_loses_secrets() -> None:
    text = "bearer abcdef123456"
    [row] = read_logs(Store(lambda *_: streams((START, line(user_agent=text)))),
                      START, END)  # fmt: skip
    assert row["template_id"] == "request_handled" and row["severity"] == "info"
    assert row["fields"] == {"status": "200", "user_agent": "[REDACTED]"}
    assert row["trace_id"] == "ab" * 16


def test_what_the_cluster_adds_to_a_log_line_is_no_field() -> None:
    """Every attribute that a manifest gives to a service comes back with its lines."""
    given = set()
    for path in MANIFESTS.rglob("*.yaml"):
        for value in ATTRIBUTES.findall(path.read_text(encoding="utf-8")):
            given |= {pair.partition("=")[0] for pair in value.split(",")}
    assert "k8s.pod.name" in given
    added = {name.replace(".", "_"): "cart-6b895f4d96-xqfk8" for name in given}
    rows = read_logs(Store(lambda *_: streams((START, line(**added)))), START, END)
    check_names(Tables(logs=rows))
    assert rows[0]["fields"] == {"status": "200"}


def test_every_unknown_name_is_reported_at_once() -> None:
    def metric(name: str, **labels: str) -> dict[str, object]:
        return {"metric": name, "labels": labels}

    tables = Tables(
        metrics=[metric("orders", result="ok"), metric("new.metric", new_label="x")],
        recovery=[metric("later.metric")],
        logs=[
            {"template_id": "request_handled", "fields": {"field_a": "", "status": ""}},
            {"template_id": "new_message", "fields": {"field_b": "", "field_c": ""}},
            {"template_id": "request_handled", "fields": {"field_d": ""}},
        ],
        k8s=[{"reason": "Killing"}, {"reason": "NewReason"}],
    )
    with pytest.raises(RecordError) as error:
        check_names(tables)
    assert str(error.value).splitlines() == [
        "names without an entry in the schema",
        "metric: later.metric, new.metric",
        "metric label: new_label",
        "log message: new_message",
        "log field: field_a, field_b, field_c, field_d",
        "pod reason: NewReason",
    ]


def test_the_payment_companys_logs_are_left_out() -> None:
    outside = Store(lambda *_: streams((START, line(service_name="payment-provider"))))
    assert read_logs(outside, START, END) == []


def test_every_page_of_the_logs_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "LOG_PAGE", 3)
    lines = [(START + n // 2, line(status=str(200 + n))) for n in range(8)]

    def answer(_: str, query: dict[str, str]) -> object:
        begin = int(query["start"]) / 1e9
        return streams(*[entry for entry in lines if entry[0] >= begin][:3])

    rows = read_logs(Store(answer), START, END)
    statuses = [row["fields"]["status"] for row in rows]  # type: ignore[index]
    assert statuses == [str(200 + n) for n in range(8)]


# Kubernetes


def test_pod_events_lose_the_real_names_and_messages() -> None:
    found = {
        "service_name": "checkout",
        "k8s_event_reason": "Unhealthy",
        "k8s_object_kind": "Pod",
        "k8s_object_name": "checkout-7d9c6b5f4-x2x8z",
    }
    names = PodNames()
    [row] = read_events(Store(lambda *_: streams((START, found))), START, END, names)
    assert row["pod"] == "checkout-1" and row["kind"] == "probe"
    assert "7d9c6b5f4" not in json.dumps(row)


def test_the_reasons_of_a_normal_run_are_known() -> None:
    """The first run on a cluster had these events. The Collector's documentation lists
    the states. It has two more, for a container that can't be set up. No plan causes
    these, so such an incident is rejected."""
    events = "Created Killing Pulled ScalingReplicaSet Scheduled Started"
    events += " SuccessfulCreate SuccessfulDelete Unhealthy"
    states = "ContainerCreating CrashLoopBackOff Completed"
    states += " ErrImagePull Error ImagePullBackOff OOMKilled"
    known = [{"reason": reason} for reason in f"{events} {states}".split()]
    check_names(Tables(k8s=known))  # type: ignore[arg-type]


def test_only_changes_of_a_pods_state_are_kept() -> None:
    pod = {"service_name": "cart", "k8s_pod_name": "cart-7d9c6b5f4-x2x8z"}
    times = [START + 10 * n for n in range(6)]

    def answer(_: str, query: dict[str, str]) -> object:
        text = query["query"]
        if text.startswith("k8s_container_ready"):
            return matrix((pod, list(zip(times, "110001", strict=True))))
        if text.startswith("k8s_container_status_reason"):
            why = {**pod, "k8s_container_status_reason": "OOMKilled"}
            return matrix((why, [(times[3], "1")]))
        if text.startswith("k8s_container_restarts"):
            return matrix((pod, list(zip(times, "000112", strict=True))))
        return matrix()

    rows = read_states(Store(answer), START, END, PodNames())
    found = [(row["kind"], row["reason"]) for row in rows]
    assert found == [
        ("state", "Ready"), ("state", "NotReady"), ("limit", "OOMKilled"),
        ("state", "NotReady"), ("state", "Ready"),
        ("event", "Restarted"), ("event", "Restarted"),
    ]  # fmt: skip


# Changes


def test_changes_after_the_window_are_left_out() -> None:
    def change(number: int, seconds: float, diff: str) -> Change:
        return Change(
            id=f"chg_{number}", time=datetime.fromtimestamp(START + seconds, UTC),
            kind=Kind.CONFIG, target="cart", actor_role=Role.CI, summary="Scale cart.",
            diff=diff,
        )  # fmt: skip

    entries = [
        change(1, -5, ""), change(2, 5, "-  replicas: 1\n+  replicas: 2"),
        change(3, 20, "+SELECT 1"), change(4, 61, ""),
    ]  # fmt: skip
    rows = read_changes(entries, START, END)
    assert [row["diff_ref"] for row in rows] == ["chg_2", "chg_3"]
    assert [row["summary"] for row in rows] == ["replicas: 1 -> 2", "Scale cart."]


# Traces


def trace(number: int, *, failed: bool = False, seconds: float = 0.02) -> list[Any]:
    begin = int((START + 1 + number / 100) * 1e9)
    span = {
        "traceId": f"{number:032x}", "spanId": "b22b1397fa3d274d", "name": "GET",
        "startTimeUnixNano": str(begin),
        "endTimeUnixNano": str(begin + int(seconds * 1e9)),
        "status": {"code": 2, "message": "ConnectError"} if failed else {},
    }  # fmt: skip
    return [span]


def jaeger(traces: list[list[Any]]) -> Store:
    def answer(path: str, query: dict[str, str]) -> object:
        assert path == "/api/v3/traces"
        low, high = (
            datetime.fromisoformat(query[f"query.start_time_{end}"]).timestamp() * 1e9
            for end in ("min", "max")
        )
        found = [t for t in traces if low <= int(t[0]["startTimeUnixNano"]) < high]
        found = found[: int(query["query.num_traces"])]
        if query["query.service_name"] != "gateway" or not found:
            return None  # Jaeger answers 404 when there is nothing.
        name = {"key": "service.name", "value": {"stringValue": "gateway"}}
        group = {
            "resource": {"attributes": [name]},
            "scopeSpans": [{"spans": t} for t in found],
        }
        return {"result": {"resourceSpans": [group]}}

    return Store(answer)


def test_every_failed_trace_is_kept_and_some_normal_ones() -> None:
    traces = [trace(n, failed=n % 10 == 0) for n in range(1000)]
    reader = TraceReader(jaeger(traces))
    reader.read(START, END)
    rows = reader.rows(START, END)
    assert sum(row["status"] == "error" for row in rows) == 100
    assert 50 <= sum(row["status"] == "ok" for row in rows) <= 140
    fewer = reader.rows(START, END, share=0.02)
    assert sum(row["status"] == "error" for row in fewer) == 100
    assert len(fewer) < len(rows)


def test_a_full_answer_is_asked_for_again_in_halves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(export, "TRACE_LIMIT", 40)
    reader = TraceReader(jaeger([trace(n, failed=True) for n in range(300)]))
    reader.read(START, END)
    assert len(reader.failed) == 300


def test_a_span_that_ends_after_the_window_is_left_out() -> None:
    reader = TraceReader(
        jaeger([trace(1, failed=True), trace(2, failed=True, seconds=90)])
    )
    reader.read(START, END)
    assert len(reader.rows(START, END)) == 1
