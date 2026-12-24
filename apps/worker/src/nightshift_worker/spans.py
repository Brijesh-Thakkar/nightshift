"""Make the spans of an investigation from its journal (OPS-01)."""

import time

from opentelemetry.context import Context
from opentelemetry.trace import Tracer

from nightshift_agent.steps import CallDone, Record, ToolDone
from nightshift_runs import tracing


class StepSpans:
    """Each step ends when it is saved. A tool began when the step before it ended."""

    def __init__(self, tracer: Tracer, parent: Context) -> None:
        self._tracer = tracer
        self._parent = parent
        self._last = time.time_ns()

    def __call__(self, record: Record) -> None:
        now, step = time.time_ns(), record.step
        if isinstance(step, CallDone):
            call = step.attempt.record
            span = self._tracer.start_span(
                f"chat {call.model}",
                self._parent,
                start_time=now - call.latency_ms * 1_000_000,
                attributes={
                    tracing.OPERATION: "chat",
                    tracing.PROVIDER: call.provider.value,
                    tracing.MODEL: call.model,
                    tracing.COST: call.cost_nano,
                    tracing.OK: step.attempt.reply is not None,
                },
            )
            if call.tokens is not None:
                span.set_attribute(tracing.INPUT_TOKENS, call.tokens.prompt)
                span.set_attribute(tracing.OUTPUT_TOKENS, call.tokens.output)
            span.end(now)
        elif isinstance(step, ToolDone):
            # The model can make up a name, so only one that gave a result is used.
            name = step.evidence.tool if step.evidence else "other"
            self._tracer.start_span(
                f"execute_tool {name}",
                self._parent,
                start_time=self._last,
                attributes={
                    tracing.OPERATION: "execute_tool",
                    tracing.TOOL: name,
                    tracing.OK: not step.result.is_error,
                },
            ).end(now)
        self._last = now
