"""OpenTelemetry traces, metrics and logs over OTLP/HTTP.

Nothing is recorded or sent when no endpoint is set. Metric labels use route templates
and fixed words, never raw paths, IDs or text from a client.
"""

import resource
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import httpx
from opentelemetry import propagate
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.utils import suppress_instrumentation
from opentelemetry.logs import SeverityNumber
from opentelemetry.metrics import (
    CallbackOptions,
    Meter,
    MeterProvider,
    NoOpMeterProvider,
    Observation,
)
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import (
    BatchLogRecordProcessor,
    LogRecordExporter,
)
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import NoOpTracerProvider, Status
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from psycopg import AsyncConnection
from redis.asyncio import Redis
from starlette.types import ASGIApp

from nightshift_shop.logs import Value

EXPORT_TIMEOUT_S = 3
# 0.5 is a boundary, because the gateway's latency objective is 500 ms.
DURATION_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 10.0,
)  # fmt: skip
# 30 is a boundary, because customers should hear about an order within 30 seconds.
DELIVERY_BUCKETS = (0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)
SEVERITIES = {
    "INFO": SeverityNumber.INFO,
    "WARNING": SeverityNumber.WARN,
    "ERROR": SeverityNumber.ERROR,
}

type Reading = Callable[[], Iterable[tuple[float, dict[str, str]]]]


class PlainStatusExporter(SpanExporter):
    """Cut the text of an exception from a span's status, and keep its class.

    The text can hold a client's input or a database address.
    """

    def __init__(self, inner: SpanExporter) -> None:
        self.inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.inner.export([without_exception_text(span) for span in spans])

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self.inner.force_flush(timeout_millis)


def without_exception_text(span: ReadableSpan) -> ReadableSpan:
    if not span.status.description:
        return span
    kind = span.status.description.partition(":")[0]
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=span.attributes,
        links=span.links,
        kind=span.kind,
        instrumentation_scope=span.instrumentation_scope,
        status=Status(span.status.status_code, kind if kind.isidentifier() else None),
        start_time=span.start_time,
        end_time=span.end_time,
    )


class Telemetry:
    def __init__(
        self,
        service: str,
        version: str,
        *,
        span_exporter: SpanExporter | None,
        log_exporter: LogRecordExporter | None,
        reader: MetricReader | None,
    ) -> None:
        # Baggage is left out: a client could use it to send text to every service.
        propagate.set_global_textmap(TraceContextTextMapPropagator())
        attributes = {
            "service.name": service,
            "service.version": version,
            "service.namespace": "shop",
        }
        described = Resource.create(attributes)
        self.enabled = bool(span_exporter or log_exporter or reader)
        self._closers: list[Callable[[], object]] = []

        self.tracer_provider: TracerProvider | NoOpTracerProvider = NoOpTracerProvider()
        if span_exporter is not None:
            # Without events, no exception text or stack trace leaves the process.
            spans = TracerProvider(
                resource=described,
                span_limits=SpanLimits(max_events=0),
                shutdown_on_exit=False,
            )
            spans.add_span_processor(
                BatchSpanProcessor(PlainStatusExporter(span_exporter))
            )
            self.tracer_provider = spans
            self._closers.append(spans.shutdown)

        self.meter_provider: MeterProvider = NoOpMeterProvider()
        if reader is not None:
            meters = SdkMeterProvider([reader], described, shutdown_on_exit=False)
            self.meter_provider = meters
            self._closers.append(meters.shutdown)

        self._logger = None
        if log_exporter is not None:
            records = LoggerProvider(described, shutdown_on_exit=False)
            records.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
            self._logger = records.get_logger("shop")
            self._closers.append(records.shutdown)

        self.tracer = self.tracer_provider.get_tracer("shop")
        self.meter = self.meter_provider.get_meter("shop")

    @classmethod
    def for_endpoint(
        cls, service: str, version: str, endpoint: str | None, metric_interval_s: float
    ) -> Telemetry:
        if endpoint is None:
            return cls(
                service, version, span_exporter=None, log_exporter=None, reader=None
            )
        base = endpoint.rstrip("/")
        return cls(
            service,
            version,
            span_exporter=OTLPSpanExporter(
                f"{base}/v1/traces", timeout=EXPORT_TIMEOUT_S
            ),
            log_exporter=OTLPLogExporter(f"{base}/v1/logs", timeout=EXPORT_TIMEOUT_S),
            reader=PeriodicExportingMetricReader(
                OTLPMetricExporter(f"{base}/v1/metrics", timeout=EXPORT_TIMEOUT_S),
                export_interval_millis=metric_interval_s * 1000,
            ),
        )

    def emit_log(
        self, severity: str, event: str, message: str, fields: dict[str, Value]
    ) -> None:
        if self._logger is not None:
            self._logger.emit(
                severity_number=SEVERITIES[severity],
                severity_text=severity,
                body=message,
                event_name=event,
                attributes={
                    name: value for name, value in fields.items() if value is not None
                },
            )

    def carrier(self) -> dict[str, str]:
        """Return the current trace context as headers, to send with a message."""
        headers: dict[str, str] = {}
        propagate.inject(headers)
        return headers

    def context_from(self, headers: Mapping[str, str]) -> Context:
        return propagate.extract(headers, context=Context())

    def instrument_app(self, app: ASGIApp) -> ASGIApp:
        if not self.enabled:
            return app
        # This service records its own metrics, whose labels are safe.
        traced: ASGIApp = OpenTelemetryMiddleware(
            app,
            tracer_provider=self.tracer_provider,
            meter_provider=NoOpMeterProvider(),
            exclude_spans=["receive", "send"],
        )
        return traced

    def instrument_http(self, client: httpx.AsyncClient) -> None:
        if self.enabled:
            HTTPXClientInstrumentor.instrument_client(
                client,
                tracer_provider=self.tracer_provider,
                meter_provider=NoOpMeterProvider(),
            )

    def instrument_redis(self, client: Redis) -> None:
        if self.enabled:
            RedisInstrumentor.instrument_client(
                client, tracer_provider=self.tracer_provider
            )

    def instrument_connection(self, connection: AsyncConnection[Any]) -> None:
        if self.enabled:
            PsycopgInstrumentor.instrument_connection(
                connection, tracer_provider=self.tracer_provider
            )

    def quiet(self) -> AbstractContextManager[None]:
        """Trace nothing inside. For loops that ask for work, mostly in vain."""
        return suppress_instrumentation()

    def shutdown(self) -> None:
        """Send what is left. Each exporter gives up after its own time limit."""
        for close in self._closers:
            close()


class Metrics:
    def __init__(self, meter: Meter) -> None:
        self.meter = meter
        self.requests = meter.create_counter(
            "http.server.requests", description="Requests answered."
        )
        self.errors = meter.create_counter(
            "http.server.errors", description="Requests answered with a 5xx status."
        )
        self.request_duration = meter.create_histogram(
            "http.server.request.duration",
            unit="s",
            explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
        )
        self.call_duration = meter.create_histogram(
            "http.client.request.duration",
            unit="s",
            description="One attempt to call another service.",
            explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
        )
        self.cache = meter.create_counter(
            "cache.requests", description="Cache lookups by result."
        )
        self.orders = meter.create_counter("orders", description="Orders by result.")
        self.payments = meter.create_counter(
            "payments", description="Payments by result."
        )
        self.events = meter.create_counter(
            "messaging.events", description="Order events handled, by result."
        )
        self.delivery = meter.create_histogram(
            "messaging.delivery.duration",
            unit="s",
            description="From sending an order event until it was handled.",
            explicit_bucket_boundaries_advisory=DELIVERY_BUCKETS,
        )
        self.gauge(
            "process.memory.usage", "By", "Resident memory.", lambda: [
                (resident_memory(), {})
            ],
        )  # fmt: skip

    def gauge(self, name: str, unit: str, description: str, read: Reading) -> None:
        def observe(options: CallbackOptions) -> Iterable[Observation]:
            return [Observation(value, labels) for value, labels in read()]

        self.meter.create_observable_gauge(
            name, callbacks=[observe], unit=unit, description=description
        )


def resident_memory() -> int:
    """Return the memory in use, in bytes."""
    pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
    return pages * resource.getpagesize()
