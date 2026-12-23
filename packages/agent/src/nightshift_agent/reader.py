"""The second reader: a fresh context that can only take away.

SREGym (https://arxiv.org/abs/2605.07161) saw agents trust their first idea, so somebody
else reads the claims (PRD section 6.1, step 5). It gets the claims and the results that
they cite, and nothing of the investigation.

It can't add a cause, because `Review` has no field that could name one, and
`apply_review` only copies causes that were there before.
"""

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any

from pydantic import Field, JsonValue

from nightshift_agent.gateway.messages import ToolSpec
from nightshift_agent.tools import describe, read_arguments
from nightshift_agent.verifier import cited
from nightshift_core.diagnosis import Diagnosis, Verdict
from nightshift_core.model import StrictModel, Text
from nightshift_telemetry.answer import compact, estimate_tokens

MAX_EVIDENCE_TOKENS = 20_000
MAX_UNKNOWNS = 10
_CLAIMS = {"verdict", "root_causes", "propagation", "rejected_hypotheses"}

CLAIMS = ToolSpec(
    name="get_claims",
    description="The claims and the results that they cite. Already called for you.",
    parameters={
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
)


class Judgement(StrEnum):
    SUPPORTED = "supported"
    WEAKENED = "weakened"
    REFUTED = "refuted"


class NewConfidence(StrictModel):
    """A lower confidence for the root cause with this rank."""

    rank: Annotated[int, Field(ge=1, le=5)]
    confidence: Annotated[float, Field(ge=0, le=1)]


class Review(StrictModel):
    judgement: Judgement
    confidences: Annotated[tuple[NewConfidence, ...], Field(max_length=5)]
    reasons: Annotated[tuple[Text, ...], Field(max_length=3)]


REVIEW = describe("submit_review", "Give your review of the claims.", Review)


def read_review(arguments: Mapping[str, JsonValue] | None) -> Review:
    return read_arguments(Review, arguments)


def apply_review(diagnosis: Diagnosis, review: Review) -> Diagnosis:
    """Lower confidences, or turn the answer into "insufficient evidence"."""
    if review.judgement is Judgement.REFUTED:
        reason = " ".join(review.reasons) or "The evidence doesn't show this."
        return diagnosis.model_copy(
            update={
                "verdict": Verdict.INSUFFICIENT_EVIDENCE,
                "root_causes": (),
                "propagation": (),
                "proposed_actions": (),
                "unknowns": add_unknown(diagnosis, f"Second reader: {reason}"),
            }
        )
    lower = {item.rank: item.confidence for item in review.confidences}
    causes = tuple(
        cause.model_copy(
            update={"confidence": min(cause.confidence, lower.get(cause.rank, 1.0))}
        )
        for cause in diagnosis.root_causes
    )
    return diagnosis.model_copy(update={"root_causes": causes})


def add_unknown(diagnosis: Diagnosis, text: str) -> tuple[str, ...]:
    """Add a line that must not get lost, even if the list is full."""
    return (*diagnosis.unknowns[: MAX_UNKNOWNS - 1], text[:400])


def claims_and_evidence(
    diagnosis: Diagnosis, results: Mapping[str, Mapping[str, Any]]
) -> str:
    """`results` maps each evidence ID to its query and the text the agent saw."""
    evidence: list[dict[str, object]] = []
    left_out: list[str] = []
    room = MAX_EVIDENCE_TOKENS
    for evidence_id in cited(diagnosis):
        item = {"evidence_id": evidence_id, **results.get(evidence_id, {})}
        room -= estimate_tokens(compact(item))
        if room < 0:
            left_out.append(evidence_id)
        else:
            evidence.append(item)
    claims = json.loads(diagnosis.model_dump_json(by_alias=True, include=_CLAIMS))
    return compact(
        {"claims": claims, "evidence": evidence, "evidence_left_out": left_out}
    )
