"""One run: what a system answered to one incident, and what that cost."""

from enum import StrEnum
from typing import Annotated

from pydantic import Field, ValidationError

from nightshift_agent.gateway.gateway import CallRecord
from nightshift_agent.steps import SecondRead, Verification
from nightshift_core.diagnosis import Diagnosis
from nightshift_core.model import IncidentId, StrictModel


class Stop(StrEnum):
    """Why the run ended, as reported by the code that ran it."""

    ANSWERED = "answered"
    REFUSAL = "refusal"
    PROVIDER_ERROR = "provider_error"
    BUDGET_EXHAUSTED = "budget_exhausted"


class Outcome(StrEnum):
    """How the run counts. Everything except ANSWERED is wrong."""

    ANSWERED = "answered"
    REFUSAL = "refusal"
    PROVIDER_ERROR = "provider_error"
    BUDGET_EXHAUSTED = "budget_exhausted"
    INVALID_OUTPUT = "invalid_output"


type _Count = Annotated[int, Field(ge=0)] | None
type _Amount = Annotated[float, Field(ge=0)] | None


class Usage(StrictModel):
    """None means that a value wasn't measured. It never means zero."""

    cost_usd: _Amount
    wall_seconds: _Amount
    input_tokens: _Count
    output_tokens: _Count
    turns: _Count


class AgentDetails(StrictModel):
    """What only a system with an LLM has: its checks, and every call it made."""

    detail: Annotated[str, Field(max_length=1000)]
    verification: Verification
    reasons: tuple[str, ...]
    second_read: SecondRead
    calls: tuple[CallRecord, ...]


class Run(StrictModel):
    """`raw_output` is the system's own text. The diagnosis is always read from it."""

    incident_id: IncidentId
    seed: Annotated[int, Field(ge=0)]
    stop: Stop
    raw_output: Annotated[str, Field(max_length=200_000)] | None
    usage: Usage
    agent: AgentDetails | None = None

    def read(self) -> tuple[Outcome, Diagnosis | None]:
        if self.stop is not Stop.ANSWERED:
            return Outcome(self.stop.value), None
        try:
            diagnosis = Diagnosis.model_validate_json(self.raw_output or "")
        except ValidationError:
            return Outcome.INVALID_OUTPUT, None
        return Outcome.ANSWERED, diagnosis
