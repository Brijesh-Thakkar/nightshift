"""Reads one incident out of Prometheus, Loki, Jaeger and the change log.

Everything is mapped to the names in telemetry_schema.yaml. What the schema doesn't know
is an error, because the agent would only see a placeholder. `check_names` reports
all of them at once, because the next try takes twenty minutes. The payment company is
an outsider: its pods and logs are left out, as a real shop couldn't see them either.
"""

import hashlib
import json
import math
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from urllib.parse import urlencode

from nightshift_core.components import ComponentId
from nightshift_recorder.metrics import METRICS, STEP_S, Metric
from nightshift_recorder.settings_text import settings_text
from nightshift_telemetry.redaction import redact
from nightshift_telemetry.schema import SCHEMA, TEMPLATES, Rule, Section

MAX_VALUE = 256
# Every value comes at least each 10 seconds. After three missing ones, it is gone.
# Without this, Prometheus shows a deleted pod for five more minutes.
FORGET_S = 30
LOG_PAGE = 5000
TRACE_SLICE_S = 10.0
TRACE_LIMIT = 3000
NORMAL_SHARE = 0.1
COMPONENTS = {component.value for component in ComponentId}
OUTSIDER = ComponentId.PAYMENT_PROVIDER.value
# These start the traces. Everything else is part of one of them.
FIRST_SERVICES = ("gateway", "checkout", "inventory", "notifier")
# What the Collector and Loki add to each line, and what has a column of its own.
NOT_FIELDS = {
    "detected_level", "event", "flags", "k8s_pod_name", "observed_timestamp",
    "scope_name",
    "service_instance_id", "service_name", "service_namespace", "service_version",
    "severity_number", "severity_text", "span_id", "telemetry_sdk_language",
    "telemetry_sdk_name", "telemetry_sdk_version", "trace_id",
}  # fmt: skip
ERROR = 2  # The number of the status in OTLP.


class RecordError(RuntimeError):
    """The incident can't be recorded. The message says nothing about what it is."""


class Reply(Protocol):
    @property
    def status(self) -> int: ...
    def json(self) -> Any: ...  # noqa: ANN401


class Source(Protocol):
    """An HTTP connection to one of the stores. `get` fails unless it answers 200."""

    def get(self, path: str, **query: str | int) -> Any: ...  # noqa: ANN401
    def request(self, method: str, path: str) -> Reply: ...


class LoggedChange(Protocol):
    """An entry of the change log, as lab/deploy/changes.py writes it."""

    @property
    def id(self) -> str: ...
    @property
    def time(self) -> datetime: ...
    @property
    def kind(self) -> str: ...
    @property
    def target(self) -> str: ...
    @property
    def actor_role(self) -> str: ...
    @property
    def summary(self) -> str: ...
    @property
    def diff(self) -> str: ...


type Row = dict[str, object]


@dataclass
class Tables:
    metrics: list[Row] = field(default_factory=list)
    logs: list[Row] = field(default_factory=list)
    traces: list[Row] = field(default_factory=list)
    changes: list[Row] = field(default_factory=list)
    k8s: list[Row] = field(default_factory=list)
    recovery: list[Row] = field(default_factory=list)


def moment(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


# Metrics


def series(
    prometheus: Source, query: str, start: float, end: float, step: float = STEP_S
) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
    """Return the labels and samples of each series. NaN and infinity are left out."""
    if end < start:
        return []
    answer = prometheus.get(
        "/api/v1/query_range", query=query, start=f"{start:.3f}", end=f"{end:.3f}",
        step=f"{step:g}", lookback_delta=FORGET_S,
    )  # fmt: skip
    return [
        (
            {k: v for k, v in item["metric"].items() if k != "__name__"},
            [
                (float(time), float(value))
                for time, value in item["values"]
                if math.isfinite(float(value))
            ],
        )
        for item in answer["data"]["result"]
    ]


def read_metrics(
    prometheus: Source, start: float, end: float, wanted: Iterable[Metric] = METRICS
) -> list[Row]:
    rows: list[Row] = []
    for metric in wanted:
        for labels, samples in series(prometheus, metric.query, start, end):
            service = labels.pop("service_name", "")
            if service not in COMPONENTS:
                continue
            shown = {metric.labels.get(k, k): v for k, v in labels.items() if v}
            rows.extend(
                {
                    "ts": moment(time),
                    "service": service,
                    "metric": metric.name,
                    "labels": {**shown, **metric.fixed},
                    "value": value,
                }
                for time, value in samples
            )
    return rows


def missing_metrics(rows: Sequence[Row]) -> list[str]:
    """Return the metrics without any sample. An empty one may be a wrong name."""
    there = {row["metric"] for row in rows}
    return [metric.name for metric in METRICS if metric.name not in there]


# Logs and Kubernetes events


def log_entries(
    loki: Source, query: str, start: float, end: float
) -> Iterator[tuple[int, dict[str, str]]]:
    """Read every line of a query, oldest first. Loki gives them out in pages."""
    begin, stop = int(start * 1e9), int(end * 1e9)
    seen: set[str] = set()
    while begin < stop:
        answer = loki.get(
            "/loki/api/v1/query_range", query=query, start=begin, end=stop,
            limit=LOG_PAGE, direction="forward",
        )  # fmt: skip
        page = sorted(
            (
                (int(time), stream["stream"])
                for stream in answer["data"]["result"]
                for time, *_ in stream["values"]
            ),
            key=lambda entry: entry[0],
        )
        for time, labels in page:
            key = f"{time} {json.dumps(labels, sort_keys=True)}"
            # The next page starts with the last moment of this one.
            if key not in seen:
                yield time, labels
        if len(page) < LOG_PAGE:
            return
        last = page[-1][0]
        if last == begin:
            raise RecordError("too many log lines at the same moment")
        seen = {
            f"{time} {json.dumps(labels, sort_keys=True)}"
            for time, labels in page
            if time == last
        }
        begin = last


def read_logs(loki: Source, start: float, end: float) -> list[Row]:
    rows: list[Row] = []
    query = '{service_name=~".+"} | event!=""'
    for time, labels in log_entries(loki, query, start, end):
        service = labels.get("service_name", "")
        if service not in COMPONENTS or service == OUTSIDER:
            continue
        fields = {k: v for k, v in labels.items() if k not in NOT_FIELDS and v}
        rows.append(
            {
                "ts": moment(time / 1e9),
                "service": service,
                "severity": labels.get("severity_text", "info").lower(),
                "template_id": labels["event"],
                "fields": {k: redact(v[:MAX_VALUE]) for k, v in fields.items()},
                "trace_id": labels.get("trace_id") or None,
            }
        )
    return rows


class PodNames:
    """Calls pods `cart-1`, `cart-2`. The real names look like secrets."""

    def __init__(self) -> None:
        self.known: dict[str, str] = {}
        self.counts: dict[str, int] = {}

    def short(self, service: str, pod: str) -> str:
        if pod not in self.known:
            self.counts[service] = self.counts.get(service, 0) + 1
            self.known[pod] = f"{service}-{self.counts[service]}"
        return self.known[pod]


def read_events(loki: Source, start: float, end: float, names: PodNames) -> list[Row]:
    rows: list[Row] = []
    query = '{service_name=~".+"} | k8s_event_reason!=""'
    for time, labels in log_entries(loki, query, start, end):
        service = labels["service_name"]
        if service not in COMPONENTS or service == OUTSIDER:
            continue
        named = labels.get("k8s_object_name") or labels.get("k8s_pod_name", "")
        is_pod = labels.get("k8s_object_kind", "Pod") == "Pod"
        reason = labels["k8s_event_reason"]
        kind = {"Unhealthy": "probe"}.get(reason, "event")
        # The message is left out. It can hold addresses and settings.
        rows.append(
            {
                "ts": moment(time / 1e9),
                "service": service,
                "pod": names.short(service, named) if is_pod else service,
                "kind": kind,
                "reason": reason,
                "count": 1,
            }
        )
    return rows


READY = 'k8s_container_ready{service_name!="payment-provider"}'
REASON = 'k8s_container_status_reason{service_name!="payment-provider"} > 0'
STATE = 'k8s_container_status_state{service_name!="payment-provider"} > 0'
RESTARTS = 'k8s_container_restarts{service_name!="payment-provider"}'


def read_states(
    prometheus: Source, start: float, end: float, names: PodNames
) -> list[Row]:
    """Turn what each container was at every step into rows for the changes only."""
    seen: dict[tuple[str, str], dict[float, str]] = {}

    def put(query: str, text: Callable[[dict[str, str], float], str]) -> None:
        for labels, samples in series(prometheus, query, start, end):
            service, pod = labels.get("service_name", ""), labels.get("k8s_pod_name")
            if service in COMPONENTS and pod:
                steps = seen.setdefault((service, pod), {})
                for time, value in samples:
                    if found := text(labels, value):
                        steps[time] = found

    # The later ones say more, so they replace the earlier ones.
    put(READY, lambda _, value: "Ready" if value else "NotReady")
    put(STATE, lambda labels, _: state_name(labels.get("k8s_container_status_state")))
    put(REASON, lambda labels, _: labels.get("k8s_container_status_reason", ""))
    rows: list[Row] = []

    def add(
        time: float, service: str, pod: str, kind: str, reason: str, count: int
    ) -> None:
        short = names.short(service, pod)
        rows.append(
            {
                "ts": moment(time),
                "service": service,
                "pod": short,
                "kind": kind,
                "reason": reason,
                "count": count,
            }
        )

    for (service, pod), steps in seen.items():
        before = ""
        for time, reason in sorted(steps.items()):
            if reason != before:
                kind = "limit" if reason == "OOMKilled" else "state"
                add(time, service, pod, kind, reason, 1)
            before = reason
    for labels, samples in series(prometheus, RESTARTS, start, end):
        service, pod = labels.get("service_name", ""), labels.get("k8s_pod_name", "")
        if service not in COMPONENTS:
            continue
        for (_, old), (time, new) in zip(samples, samples[1:], strict=False):
            if new > old:
                add(time, service, pod, "event", "Restarted", int(new - old))
    return rows


def state_name(state: str | None) -> str:
    # "running" adds nothing to ready or not ready.
    return {"terminated": "Terminated", "waiting": "Pending"}.get(state or "", "")


# Changes


def read_changes(
    changes: Iterable[LoggedChange], start: float, end: float
) -> list[Row]:
    return [
        {
            "ts": change.time.isoformat(),
            "kind": str(change.kind),
            "target": change.target,
            "actor_role": str(change.actor_role),
            "summary": redact(settings_text(change.diff) or change.summary),
            "diff_ref": change.id,
        }
        for change in changes
        if start <= change.time.timestamp() <= end
    ]


# Names


def check_names(tables: Tables) -> None:
    """Raise one error with every name that isn't in the schema."""
    metrics = [*tables.metrics, *tables.recovery]
    found: dict[str, tuple[set[object], Collection[str]]] = {
        "metric": ({row["metric"] for row in metrics}, SCHEMA.metrics),
        "metric label": (_keys(metrics, "labels"), _known(Section.METRIC_LABELS)),
        "log message": ({row["template_id"] for row in tables.logs}, TEMPLATES),
        "log field": (_keys(tables.logs, "fields"), _known(Section.LOG_FIELDS)),
        "pod reason": (
            {row["reason"] for row in tables.k8s},
            _known(Section.POD_FIELDS)["reason"].values or (),
        ),
    }
    lines = [
        f"{kind}: {', '.join(sorted(map(str, unknown)))}"
        for kind, (names, known) in found.items()
        if (unknown := names - set(known))
    ]
    if lines:
        raise RecordError("\n".join(["names without an entry in the schema", *lines]))


def _known(section: Section) -> Mapping[str, Rule]:
    return SCHEMA.sections[section]


def _keys(rows: Sequence[Row], column: str) -> set[object]:
    return {name for row in rows for name in cast("dict[str, str]", row[column])}


# Traces


@dataclass
class TraceReader:
    """Reads traces while the incident goes on. Jaeger forgets the oldest ones.

    Every trace with an error is kept, and of the others a share that depends on
    nothing but the trace ID.
    """

    jaeger: Source
    kept: dict[str, list[Row]] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)
    reads: list[tuple[float, float]] = field(default_factory=list)

    def read(self, start: float, end: float) -> None:
        self.reads.append((start, end))
        begin = start
        while begin < end:
            stop = min(end, begin + TRACE_SLICE_S)
            for service in FIRST_SERVICES:
                self._slice(service, begin, stop)
            begin = stop

    def _slice(self, service: str, start: float, end: float) -> None:
        found = self._search(service, start, end)
        if len(found) >= TRACE_LIMIT:
            if end - start < 0.1:
                raise RecordError("too many traces at the same moment")
            middle = (start + end) / 2
            self._slice(service, start, middle)
            self._slice(service, middle, end)
            return
        for name, spans in found.items():
            self._keep(name, spans)

    def _search(self, service: str, start: float, end: float) -> dict[str, list[Row]]:
        """Return the spans of each trace that began in this time."""
        query = {
            "query.service_name": service,
            "query.start_time_min": moment(start).replace("+00:00", "Z"),
            "query.start_time_max": moment(end).replace("+00:00", "Z"),
            "query.num_traces": TRACE_LIMIT,
        }
        answer = self.jaeger.request("GET", f"/api/v3/traces?{urlencode(query)}")
        if answer.status == 404:  # Its way to say that there are none.
            return {}
        if answer.status != 200:
            raise RecordError(f"Jaeger answered {answer.status}")
        found: dict[str, list[Row]] = {}
        for group in answer.json()["result"]["resourceSpans"]:
            named = {
                item["key"]: item["value"].get("stringValue", "")
                for item in group["resource"]["attributes"]
            }
            for scope in group["scopeSpans"]:
                for span in scope["spans"]:
                    row = span_row(named["service.name"], span)
                    found.setdefault(str(row["trace_id"]), []).append(row)
        return found

    def _keep(self, name: str, spans: list[Row]) -> None:
        if any(span["status"] == "error" for span in spans):
            self.failed.add(name)
        elif not sampled(name, NORMAL_SHARE):
            return
        # A trace can grow, so the longer answer is the better one.
        if len(spans) >= len(self.kept.get(name, [])):
            self.kept[name] = spans

    def rows(self, start: float, end: float, share: float = NORMAL_SHARE) -> list[Row]:
        """Return the spans that ended in the window, with fewer normal traces."""
        return [
            {**span, "start": moment(float(str(span["start"])))}
            for name, spans in self.kept.items()
            if name in self.failed or sampled(name, share)
            for span in spans
            if start <= float(str(span["start"]))
            and float(str(span["start"])) + float(str(span["duration"])) / 1000 <= end
            and span["service"] in COMPONENTS
        ]


def sampled(trace_id: str, share: float) -> bool:
    digest = hashlib.sha256(trace_id.encode()).digest()
    return int.from_bytes(digest[:8]) < share * 2**64


def span_row(service: str, span: dict[str, Any]) -> Row:
    begin, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
    return {
        "trace_id": span["traceId"],
        "span_id": span["spanId"],
        "parent_id": span.get("parentSpanId") or None,
        "service": service,
        "operation": redact(span["name"][:MAX_VALUE]),
        "start": begin / 1e9,
        "duration": (end - begin) / 1e6,
        "status": "error" if span["status"].get("code") == ERROR else "ok",
    }
