"""What the agent says to a model and hears back, in no provider's own format.

`ModelTurn.blocks` is the exception: it holds the provider's blocks as they arrived.
They go back unchanged, because a changed thinking block can fail the next request.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from nightshift_core.model import StrictModel

type Count = Annotated[int, Field(ge=0)]


class Effort(StrEnum):
    """How much the model may think."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ToolSpec(StrictModel):
    name: Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,63}$")]
    description: str
    parameters: dict[str, JsonValue]


class UserText(StrictModel):
    """Fixed text from our own code. It never holds telemetry (PRD section 6.6)."""

    kind: Literal["user"] = "user"
    text: str


class HarnessCall(StrictModel):
    """A tool call that our code made before the model's first turn."""

    kind: Literal["harness_call"] = "harness_call"
    call_id: str
    name: str


class ModelTurn(StrictModel):
    kind: Literal["model"] = "model"
    blocks: tuple[JsonValue, ...]


class CallResult(StrictModel):
    call_id: str
    name: str
    content: str
    is_error: bool = False


class Results(StrictModel):
    """All results of one turn. Telemetry reaches the model here and nowhere else."""

    kind: Literal["results"] = "results"
    results: Annotated[tuple[CallResult, ...], Field(min_length=1)]


class Notice(StrictModel):
    """Fixed text from our own code, later in the conversation."""

    kind: Literal["notice"] = "notice"
    text: str


type Message = Annotated[
    UserText | HarnessCall | ModelTurn | Results | Notice, Field(discriminator="kind")
]


class Request(StrictModel):
    model: str
    effort: Effort
    max_output: Annotated[int, Field(gt=0)]
    system: str
    tools: tuple[ToolSpec, ...]
    messages: tuple[Message, ...]


class Ending(StrEnum):
    """Why the model stopped, as far as the agent cares."""

    TOOL_USE = "tool_use"
    ANSWER = "answer"  # It finished without asking for a tool.
    CUT_OFF = "cut_off"
    REFUSAL = "refusal"
    UNUSABLE = "unusable"  # A malformed call, or a reason that we don't know.


class ToolCall(StrictModel):
    """`arguments` is None if the model didn't send a JSON object."""

    call_id: str
    name: str
    arguments: dict[str, JsonValue] | None


class Tokens(StrictModel):
    """`input` leaves out what was read from or written to the cache.

    `output` includes thinking, because every provider charges for it.
    """

    input: Count
    cache_read: Count
    cache_write: Count
    output: Count

    @property
    def prompt(self) -> int:
        return self.input + self.cache_read + self.cache_write


class Reply(StrictModel):
    """`calls` is empty unless `ending` is TOOL_USE, so nothing else can be run."""

    ending: Ending
    reason: Annotated[str, Field(max_length=100)]  # The provider's own word for it.
    model: Annotated[str, Field(max_length=200)]  # What the provider says it used.
    text: str
    calls: tuple[ToolCall, ...]
    blocks: tuple[JsonValue, ...]
    unknown_blocks: tuple[str, ...] = ()
    tokens: Tokens
