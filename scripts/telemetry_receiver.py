"""A small OTLP/HTTP receiver that keeps what it gets, for tests."""

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span


@dataclass(frozen=True)
class ReceivedSpan:
    service: str
    name: str
    trace_id: str
    span_id: str
    parent_id: str
    linked_spans: tuple[str, ...]


@dataclass
class Received:
    port: int = 0
    traces: list[ExportTraceServiceRequest] = field(default_factory=list)
    metrics: list[ExportMetricsServiceRequest] = field(default_factory=list)
    logs: list[ExportLogsServiceRequest] = field(default_factory=list)

    def spans(self) -> list[ReceivedSpan]:
        return [
            read_span(service_of(group.resource.attributes), span)
            for request in self.traces
            for group in request.resource_spans
            for scope in group.scope_spans
            for span in scope.spans
        ]

    def metric_names(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for request in self.metrics:
            for group in request.resource_metrics:
                names = found.setdefault(service_of(group.resource.attributes), set())
                for scope in group.scope_metrics:
                    names.update(metric.name for metric in scope.metrics)
        return found

    def log_events(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for request in self.logs:
            for group in request.resource_logs:
                names = found.setdefault(service_of(group.resource.attributes), set())
                for scope in group.scope_logs:
                    names.update(record.event_name for record in scope.log_records)
        return found


def service_of(attributes: Iterable[KeyValue]) -> str:
    for item in attributes:
        if item.key == "service.name":
            return str(item.value.string_value)
    return "unknown"


def read_span(service: str, span: Span) -> ReceivedSpan:
    return ReceivedSpan(
        service=service,
        name=span.name,
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent_id=span.parent_span_id.hex(),
        linked_spans=tuple(link.span_id.hex() for link in span.links),
    )


@contextmanager
def telemetry_receiver() -> Iterator[Received]:
    received = Received()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/v1/traces":
                received.traces.append(ExportTraceServiceRequest.FromString(body))
            elif self.path == "/v1/metrics":
                received.metrics.append(ExportMetricsServiceRequest.FromString(body))
            elif self.path == "/v1/logs":
                received.logs.append(ExportLogsServiceRequest.FromString(body))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *arguments: object) -> None:
            """Print nothing."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    received.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
