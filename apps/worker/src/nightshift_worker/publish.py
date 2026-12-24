"""Turn the private journal of a run into what the public may see.

The journal has the model's own blocks, hidden thinking and the names it made up.
Only the parts listed in nightshift_runs/events.py come out of here, each checked by
its schema.
"""

import json

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.messages import ToolCall
from nightshift_agent.ledger import UPDATE, read_update
from nightshift_agent.steps import (
    CallDone,
    CallLost,
    Checked,
    Record,
    Started,
    ToolDone,
)
from nightshift_agent.submission import SUBMIT
from nightshift_agent.tools import InvalidArguments
from nightshift_runs.events import (
    AnswerChecked,
    HypothesesChanged,
    ModelCalled,
    PublicHypothesis,
    RunEvent,
    RunResumed,
    RunStarted,
    Suspect,
    ToolUsed,
    TriageDone,
)
from nightshift_telemetry.toolbox import TOOLS, Evidence

KNOWN_TOOLS = {*TOOLS, UPDATE.name, SUBMIT.name}
MAX_RESULT = 16_000
MAX_REASON = 1000


class Publisher:
    """Feed it every step in order, also those of an earlier process."""

    def __init__(self, model: str, limits: Limits) -> None:
        self._model = model
        self._limits = limits
        self._calls: dict[str, ToolCall] = {}

    def events(self, record: Record) -> list[RunEvent]:
        step = record.step
        if isinstance(step, Started):
            return self._started(step)
        if isinstance(step, CallDone):
            return [self._model_called(step)]
        if isinstance(step, CallLost):
            return [RunResumed()]
        if isinstance(step, ToolDone):
            return self._tool_done(step)
        if isinstance(step, Checked):
            reasons = tuple(reason[:MAX_REASON] for reason in step.reasons[:30])
            return [AnswerChecked(passed=not step.reasons, reasons=reasons)]
        return []

    def _started(self, step: Started) -> list[RunEvent]:
        limits = self._limits
        found: list[RunEvent] = [
            RunStarted(
                model=self._model,
                max_cost_nano=limits.cost_nano,
                max_turns=limits.turns + limits.reader_turns + limits.spare_turns,
                max_tool_calls=limits.tool_calls,
                max_seconds=limits.wall_seconds,
            )
        ]
        if step.opening is None:
            return found
        opening = json.loads(step.opening)
        by_id = {item.evidence_id: item for item in step.evidence}
        for part in opening.values():
            evidence = by_id.get(part.get("evidence_id", ""))
            if evidence is not None:
                text = json.dumps(part, separators=(",", ":"), ensure_ascii=False)
                found.append(_used(evidence.tool, evidence, text))
        if "hint" in opening:
            found.append(
                TriageDone(
                    label=opening["hint"]["label"],
                    ranking=tuple(
                        Suspect.model_validate_json(json.dumps(item))
                        for item in opening["hint"]["ranking"]
                    ),
                )
            )
        return found

    def _model_called(self, step: CallDone) -> ModelCalled:
        call, reply = step.attempt.record, step.attempt.reply
        if reply is not None:
            self._calls = {item.call_id: item for item in reply.calls}
        return ModelCalled(
            role=call.role.value,
            ok=reply is not None,
            input_tokens=call.tokens.prompt if call.tokens else 0,
            output_tokens=call.tokens.output if call.tokens else 0,
            cost_nano=call.cost_nano,
            latency_ms=call.latency_ms,
        )

    def _tool_done(self, step: ToolDone) -> list[RunEvent]:
        result = step.result
        # The model chooses this name. One that doesn't exist isn't repeated.
        name = result.name if result.name in KNOWN_TOOLS else "unknown_tool"
        if name == UPDATE.name and not result.is_error:
            return self._hypotheses(result.call_id)
        if name == "unknown_tool" and not result.is_error:
            return []  # The second reader's own form.
        return [_used(name, step.evidence, result.content, is_error=result.is_error)]

    def _hypotheses(self, call_id: str) -> list[RunEvent]:
        call = self._calls.get(call_id)
        try:
            update = read_update(call.arguments if call else None)
        except InvalidArguments:
            return []
        return [
            HypothesesChanged(
                hypotheses=tuple(
                    PublicHypothesis.model_validate_json(item.model_dump_json())
                    for item in update.hypotheses
                )
            )
        ]


def _used(
    tool: str, evidence: Evidence | None, content: str, *, is_error: bool = False
) -> ToolUsed:
    if len(content) > MAX_RESULT:
        content = json.dumps({"cut": "This result is too long to show."})
    return ToolUsed(
        tool=tool,
        evidence_id=evidence.evidence_id if evidence else None,
        arguments=evidence.arguments if evidence else None,
        is_error=is_error,
        result=content,
    )
