"""`submit_diagnosis`: the answer as a model writes it, and as we keep it.

It differs from a Diagnosis in two ways. The order of the causes is their rank, so a
model can't number them wrongly. The arguments of an action are a list of pairs,
because a strict tool can't take an object with free keys.
"""

import json
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import Field, JsonValue, ValidationError

from nightshift_agent.tools import (
    InvalidArguments,
    describe,
    problems,
    read_arguments,
)
from nightshift_core.actions import ActionName
from nightshift_core.components import ComponentId, ComponentKind
from nightshift_core.diagnosis import (
    Diagnosis,
    EvidenceIds,
    FaultCategory,
    PropagationEdge,
    RejectedHypothesis,
    Verdict,
)
from nightshift_core.model import StrictModel, Text, UtcTime


class InvalidSubmission(InvalidArguments):
    """The answer isn't a valid diagnosis. The text goes to the model."""


class Cause(StrictModel):
    """One root cause. List the most likely one first."""

    component_id: ComponentId
    component_kind: ComponentKind
    fault_type: FaultCategory
    mechanism: Text
    onset: UtcTime
    confidence: Annotated[float, Field(ge=0, le=1)]
    evidence_ids: EvidenceIds


class Argument(StrictModel):
    name: Annotated[str, Field(max_length=32)]
    value: Annotated[str, Field(max_length=400)]


class SubmittedAction(StrictModel):
    """An action that a person could approve. Nothing is run."""

    action: ActionName
    args: Annotated[tuple[Argument, ...], Field(max_length=6)]


class Submission(StrictModel):
    verdict: Verdict
    root_causes: Annotated[tuple[Cause, ...], Field(max_length=5)]
    propagation: Annotated[tuple[PropagationEdge, ...], Field(max_length=20)]
    rejected_hypotheses: Annotated[tuple[RejectedHypothesis, ...], Field(max_length=10)]
    proposed_actions: Annotated[tuple[SubmittedAction, ...], Field(max_length=5)]
    unknowns: Annotated[tuple[Text, ...], Field(max_length=10)]


SUBMIT = describe(
    "submit_diagnosis",
    "Give your final answer. A verdict other than fault has no root_causes and no"
    " propagation.",
    Submission,
)


def read_diagnosis(arguments: Mapping[str, JsonValue] | None) -> Diagnosis:
    try:
        submitted = read_arguments(Submission, arguments)
    except InvalidArguments as error:
        raise InvalidSubmission(str(error)) from None
    data: dict[str, Any] = submitted.model_dump(mode="json", by_alias=True)
    data["schema_version"] = "1.0"
    for rank, cause in enumerate(data["root_causes"], 1):
        cause["rank"] = rank
    for action in data["proposed_actions"]:
        pairs = action["args"]
        names = [pair["name"] for pair in pairs]
        if len(set(names)) != len(names):
            raise InvalidSubmission("proposed_actions: an argument is named twice")
        action["args"] = {pair["name"]: _scalar(pair["value"]) for pair in pairs}
    try:
        return Diagnosis.model_validate_json(json.dumps(data))
    except ValidationError as error:
        raise InvalidSubmission(problems(error)) from None


def _scalar(text: str) -> bool | int | float | str:
    """Read "6" as a number and "true" as a boolean, as an action expects them."""
    try:
        value = json.loads(text)
    except ValueError:
        return text
    return value if isinstance(value, bool | int | float) else text
