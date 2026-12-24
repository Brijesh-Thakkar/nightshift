"""What the public can see of a running investigation, one event for each thing that
happened.

The worker writes these and the API reads them back through the same schema, so a
worker that was taken over can't publish anything of another shape. The journal in
`run_steps` stays private: it holds the model's own blocks.

Text in here can come from a model or from telemetry. Show it as text only (SEC-13).
"""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import EvidenceIds, FaultCategory
from nightshift_core.model import EvidenceId, StrictModel, Text, UtcTime
from nightshift_runs.states import RunState

MAX_EVENT_BYTES = 32 * 1024

type Count = Annotated[int, Field(ge=0)]
type RunId = Annotated[str, Field(pattern=r"^run_[0-9a-f]{32}$")]
type ToolName = Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,63}$")]
type ModelName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}$")]


class RunStarted(StrictModel):
    kind: Literal["run_started"] = "run_started"
    model: ModelName
    max_cost_nano: Count
    max_turns: Count
    max_tool_calls: Count
    max_seconds: Count


class Suspect(StrictModel):
    component: ComponentId
    score: Annotated[float, Field(ge=0)]


class TriageDone(StrictModel):
    """A ranking made by statistics alone, before the model saw anything."""

    kind: Literal["triage_done"] = "triage_done"
    label: Literal["statistical hint, often wrong"]
    ranking: Annotated[tuple[Suspect, ...], Field(max_length=20)]


class ModelCalled(StrictModel):
    kind: Literal["model_called"] = "model_called"
    role: Literal["investigate", "second_read"]
    ok: bool
    input_tokens: Count
    output_tokens: Count
    cost_nano: Count
    latency_ms: Count


class ToolUsed(StrictModel):
    """`arguments` and `result` are JSON, as the agent saw them after the sanitizer."""

    kind: Literal["tool_used"] = "tool_used"
    tool: ToolName
    evidence_id: EvidenceId | None
    arguments: Annotated[str, Field(max_length=4096)] | None
    is_error: bool
    result: Annotated[str, Field(max_length=16_000)]


class PublicHypothesis(StrictModel):
    id: Annotated[str, Field(pattern=r"^h[1-9]$")]
    component_id: ComponentId
    fault_type: FaultCategory
    claim: Text
    status: Literal["open", "rejected"]
    confidence: Annotated[float, Field(ge=0, le=1)]
    evidence_for: EvidenceIds
    evidence_against: EvidenceIds


class HypothesesChanged(StrictModel):
    """New hypotheses, or new versions of those with the same ID."""

    kind: Literal["hypotheses_changed"] = "hypotheses_changed"
    hypotheses: Annotated[tuple[PublicHypothesis, ...], Field(max_length=9)]


class AnswerChecked(StrictModel):
    kind: Literal["answer_checked"] = "answer_checked"
    passed: bool
    reasons: Annotated[
        tuple[Annotated[str, Field(max_length=1000)], ...], Field(max_length=30)
    ]


class RunResumed(StrictModel):
    """The worker was restarted in the middle of a call, which is made again."""

    kind: Literal["run_resumed"] = "run_resumed"


class RunFinished(StrictModel):
    kind: Literal["run_finished"] = "run_finished"
    state: RunState


type RunEvent = Annotated[
    RunStarted
    | TriageDone
    | ModelCalled
    | ToolUsed
    | HypothesesChanged
    | AnswerChecked
    | RunResumed
    | RunFinished,
    Field(discriminator="kind"),
]

EVENT: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)


class NumberedEvent(StrictModel):
    """`number` counts from 1 within a run, without gaps."""

    number: Annotated[int, Field(ge=1)]
    at: UtcTime
    event: RunEvent
