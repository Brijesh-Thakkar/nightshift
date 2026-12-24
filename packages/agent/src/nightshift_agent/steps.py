"""What is saved about a run, and what comes out of it."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field

from nightshift_agent.budget import Reservation
from nightshift_agent.gateway.gateway import Attempt, CallRecord
from nightshift_agent.gateway.messages import CallResult
from nightshift_core.diagnosis import Diagnosis
from nightshift_core.model import Sha256, StrictModel
from nightshift_telemetry.toolbox import Evidence


class Stop(StrEnum):
    """Why a run ended. Everything but ANSWERED is a failure."""

    ANSWERED = "answered"
    REFUSAL = "refusal"
    PROVIDER_ERROR = "provider_error"
    BUDGET_EXHAUSTED = "budget_exhausted"


class Verification(StrEnum):
    VERIFIED = "verified"
    FAILED = "low confidence, not verified"
    NOT_CHECKED = "not checked"


class SecondRead(StrEnum):
    DONE = "done"
    UNAVAILABLE = "unavailable"  # The model gave no usable review.
    NOT_DONE = "not done"


class Spent(StrictModel):
    input_tokens: int
    output_tokens: int
    turns: int
    tool_calls: int
    seconds: float
    cost_nano: int


class RunResult(StrictModel):
    """`raw_output` is the answer as text, also if it isn't a valid diagnosis."""

    stop: Stop
    detail: str
    diagnosis: Diagnosis | None
    raw_output: str | None
    verification: Verification
    reasons: tuple[str, ...]  # Why the verification failed, if it did.
    second_read: SecondRead
    spent: Spent
    calls: tuple[CallRecord, ...]


class Started(StrictModel):
    """`setup_sha256` covers prompts, tools, model, limits and the incident."""

    kind: Literal["started"] = "started"
    setup_sha256: Sha256
    opening: str | None
    evidence: tuple[Evidence, ...]


class CallOpened(StrictModel):
    """Saved before a call, so a crash during it can't hide what it cost."""

    kind: Literal["call_opened"] = "call_opened"
    held: Reservation
    attempt: int


class CallLost(StrictModel):
    """The process died during the call before this. Nobody has its answer."""

    kind: Literal["call_lost"] = "call_lost"


class CallDone(StrictModel):
    kind: Literal["call_done"] = "call_done"
    attempt: Attempt


class Waited(StrictModel):
    kind: Literal["waited"] = "waited"
    seconds: float


class ToolDone(StrictModel):
    """`evidence` is set if the call gave a new result."""

    kind: Literal["tool_done"] = "tool_done"
    result: CallResult
    evidence: Evidence | None = None


class Checked(StrictModel):
    kind: Literal["checked"] = "checked"
    reasons: tuple[str, ...]


class Ended(StrictModel):
    kind: Literal["ended"] = "ended"
    result: RunResult


type Step = Annotated[
    Started | CallOpened | CallLost | CallDone | Waited | ToolDone | Checked | Ended,
    Field(discriminator="kind"),
]


class Record(StrictModel):
    """`elapsed` is how long the run had worked when the step was saved."""

    index: Annotated[int, Field(ge=0)]
    elapsed: Annotated[float, Field(ge=0)]
    step: Step
