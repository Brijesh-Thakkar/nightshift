"""Trace each run from the visitor's click to the answer (OPS-01).

The ID of the trace is the random part of the run ID. So the API, the worker and a
worker that resumes after a crash all add to the same trace, without passing anything
through the queue or the database.

Spans are written to the log, one line each. That needs no other host, key or right.
This module holds every name from the GenAI conventions, which still change:
https://github.com/open-telemetry/semantic-conventions-genai. Only the attributes
listed here are written, so a prompt or a telemetry value can't get out this way.
"""

import logging
from collections.abc import Mapping, Sequence

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, Tracer
from opentelemetry.util.types import AttributeValue

logger = logging.getLogger("nightshift_runs")

OPERATION = "gen_ai.operation.name"
PROVIDER = "gen_ai.provider.name"
AGENT = "gen_ai.agent.name"
MODEL = "gen_ai.request.model"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
TOOL = "gen_ai.tool.name"
# Ours, because the conventions have nothing for these.
OK = "nightshift.ok"
STATE = "nightshift.run.state"
COST = "nightshift.cost_nano"
ATTEMPT = "nightshift.attempt"
INCIDENT = "nightshift.incident_id"

WRITTEN = frozenset(
    {
        OPERATION, PROVIDER, AGENT, MODEL, INPUT_TOKENS, OUTPUT_TOKENS, TOOL,
        OK, STATE, COST, ATTEMPT, INCIDENT,
    }
)  # fmt: skip


class LogExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        for span in spans:
            logger.info("span", extra={"span": describe(span)})
        return SpanExportResult.SUCCESS


def describe(span: ReadableSpan) -> dict[str, object]:
    """Return what may be written. Events, links and error texts are left out."""
    context = span.get_span_context()
    if context is None or span.start_time is None or span.end_time is None:
        return {"name": span.name}
    attributes: Mapping[str, AttributeValue] = span.attributes or {}
    return {
        "name": span.name,
        "trace_id": f"{context.trace_id:032x}",
        "span_id": f"{context.span_id:016x}",
        "parent_span_id": f"{span.parent.span_id:016x}" if span.parent else None,
        "service": span.resource.attributes.get("service.name"),
        "start_ms": span.start_time // 1_000_000,
        "duration_ms": (span.end_time - span.start_time) // 1_000_000,
        "attributes": {
            name: value for name, value in attributes.items() if name in WRITTEN
        },
    }


def make_tracer(service: str) -> Tracer:
    """Make a tracer of our own. It ignores OTEL_* settings that name another host."""
    provider = TracerProvider(
        sampler=ALWAYS_ON,
        resource=Resource({"service.name": service}),
        shutdown_on_exit=False,
    )
    provider.add_span_processor(SimpleSpanProcessor(LogExporter()))
    return provider.get_tracer("nightshift")


def run_context(run_id: str) -> Context:
    """The common parent of all spans of a run."""
    number = run_id.removeprefix("run_")
    return trace.set_span_in_context(
        NonRecordingSpan(
            SpanContext(
                trace_id=int(number, 16),
                span_id=int(number[:16], 16) or 1,
                is_remote=True,
                trace_flags=TraceFlags(TraceFlags.SAMPLED),
            )
        ),
        Context(),
    )
