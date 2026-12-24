"""What the public endpoints take and return (PRD section 10.1).

Everything read from the database goes through these schemas again, so neither the
worker nor a script can make the API return anything of another shape.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, WithJsonSchema

from nightshift_api.visitors import normal_address
from nightshift_core.actions import Action
from nightshift_core.alert import Alert
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory
from nightshift_core.model import IncidentId, Sha256, StrictModel, Text, UtcTime
from nightshift_runs.events import Count, ModelName, NumberedEvent, RunId
from nightshift_runs.states import Reason, RunState


def _is_an_address(text: str) -> str:
    normal_address(text)
    return text


type Address = Annotated[
    str,
    Field(max_length=45),
    AfterValidator(_is_an_address),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string", "format": "ipv4"},
                {"type": "string", "format": "ipv6"},
            ]
        }
    ),
]


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class Incident(StrictModel):
    id: IncidentId
    difficulty: Difficulty
    alert: Alert


class Live(StrEnum):
    """Whether a run can be started now. If not, the recorded runs still play."""

    OPEN = "open"
    USED_UP = "used_up"  # Today's live runs are used up.
    OFF = "off"


class Incidents(StrictModel):
    """Show `notice` before a visitor starts a run."""

    live: Live
    notice: Annotated[str, Field(max_length=400)] | None
    incidents: Annotated[tuple[Incident, ...], Field(max_length=50)]


class StartRun(StrictModel):
    """Sent by the edge, not by a browser. The edge has checked the visitor's token.

    docs/adr/0012-runs.md says why the edge does that, and what the browser sends.
    """

    incident_id: IncidentId
    idempotency_key: Annotated[
        str,
        Field(
            pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
        ),
    ]
    visitor_address: Address
    challenge_sha256: Sha256


class StartedRun(StrictModel):
    id: RunId


class Spent(StrictModel):
    input_tokens: Count
    output_tokens: Count
    turns: Count
    tool_calls: Count
    seconds: Annotated[float, Field(ge=0)]
    cost_nano: Count


class Result(StrictModel):
    diagnosis: Diagnosis | None
    verification: Literal["verified", "low confidence, not verified", "not checked"]
    reasons: Annotated[
        tuple[Annotated[str, Field(max_length=1000)], ...], Field(max_length=30)
    ]
    second_read: Literal["done", "unavailable", "not done"]
    spent: Spent


class TrueFault(StrictModel):
    component_id: ComponentId
    fault_type: FaultCategory
    description: Text
    onset: UtcTime


class Answer(StrictModel):
    """What really happened. No faults means that nothing was wrong."""

    kind: Literal["single", "compound", "no_fault", "attack"]
    faults: Annotated[tuple[TrueFault, ...], Field(max_length=2)]
    paths: Annotated[
        tuple[Annotated[tuple[ComponentId, ...], Field(max_length=10)], ...],
        Field(max_length=20),
    ]
    accepted_actions: Annotated[tuple[Action, ...], Field(max_length=10)]


class Run(StrictModel):
    """`answer` stays null until the run has finished, however it ended."""

    id: RunId
    incident_id: IncidentId
    state: RunState
    reason: Reason | None
    model: ModelName | None
    created_at: UtcTime
    started_at: UtcTime | None
    finished_at: UtcTime | None
    result: Result | None
    answer: Answer | None


class RunEvents(StrictModel):
    """Ask again with the last number. A finished run without `more` is complete."""

    state: RunState
    events: Annotated[tuple[NumberedEvent, ...], Field(max_length=100)]
    more: bool


class Interval(StrictModel):
    """A rate with its 95% interval. Null if no run counts for it."""

    value: Annotated[float, Field(ge=0, le=1)]
    low: Annotated[float, Field(ge=0, le=1)]
    high: Annotated[float, Field(ge=0, le=1)]


class Benchmark(StrictModel):
    file: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,200}$")]
    system: Annotated[str, Field(max_length=100)]
    model: Annotated[str, Field(max_length=100)] | None
    split: Literal["dev", "validation", "test"]
    git_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{7,40}$")]
    dataset_sha256: Sha256
    incidents: Count
    seeds: Count
    runs: Count
    metrics: dict[Annotated[str, Field(max_length=60)], Interval | None]


class Benchmarks(StrictModel):
    """Results from committed files. An empty list means that none exist yet."""

    benchmarks: Annotated[tuple[Benchmark, ...], Field(max_length=100)]
