"""The shop's traces, metrics and OTLP logs, without a network."""

import io
import json

from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from shop_testing import points

from nightshift_shop.logs import ShopLog
from nightshift_shop.telemetry import Metrics, Telemetry, resident_memory


def test_nothing_is_recorded_without_an_endpoint() -> None:
    telemetry = Telemetry.for_endpoint("cart", "1", None, 10)
    assert telemetry.enabled is False
    with telemetry.tracer.start_as_current_span("work") as span:
        assert not span.is_recording()
    assert telemetry.carrier() == {}
    telemetry.shutdown()


def test_a_log_line_has_the_ids_of_its_span_and_is_also_exported() -> None:
    spans, records = InMemorySpanExporter(), InMemoryLogRecordExporter()
    telemetry = Telemetry(
        "cart", "1.2.3", span_exporter=spans, log_exporter=records, reader=None
    )
    stream = io.StringIO()
    log = ShopLog("cart", "1.2.3", stream, telemetry.emit_log)
    with telemetry.tracer.start_as_current_span("work"):
        log.info("order_placed", "Order placed.", order_id="o1")
    telemetry.shutdown()

    line = json.loads(stream.getvalue())
    [span] = spans.get_finished_spans()
    assert span.context is not None
    assert line["trace_id"] == f"{span.context.trace_id:032x}"
    assert line["span_id"] == f"{span.context.span_id:016x}"
    [exported] = records.get_finished_logs()
    assert exported.log_record.event_name == "order_placed"
    assert exported.log_record.body == "Order placed."
    assert exported.log_record.trace_id == span.context.trace_id
    assert exported.log_record.attributes == {"order_id": "o1"}
    assert exported.resource.attributes["service.name"] == "cart"
    assert exported.resource.attributes["service.version"] == "1.2.3"


def test_exception_text_is_not_exported() -> None:
    spans = InMemorySpanExporter()
    telemetry = Telemetry(
        "cart", "1", span_exporter=spans, log_exporter=None, reader=None
    )
    try:
        with telemetry.tracer.start_as_current_span("work"):
            raise ValueError("hunter2")
    except ValueError:
        pass
    telemetry.shutdown()
    [span] = spans.get_finished_spans()
    assert span.status.status_code.name == "ERROR"
    assert "hunter2" not in span.to_json()


def test_only_the_trace_context_is_passed_on() -> None:
    telemetry = Telemetry(
        "cart",
        "1",
        span_exporter=InMemorySpanExporter(),
        log_exporter=None,
        reader=None,
    )
    with telemetry.tracer.start_as_current_span("work"):
        assert set(telemetry.carrier()) == {"traceparent"}
    telemetry.shutdown()


def test_memory_is_reported_in_bytes() -> None:
    reader = InMemoryMetricReader()
    telemetry = Telemetry(
        "cart", "1", span_exporter=None, log_exporter=None, reader=reader
    )
    Metrics(telemetry.meter)
    [(_, value)] = points(reader, "process.memory.usage")
    assert 10_000_000 < value < 4_000_000_000
    assert 10_000_000 < resident_memory() < 4_000_000_000
    telemetry.shutdown()
