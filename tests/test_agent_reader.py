"""The second reader can only take away (PRD section 6.1, step 5)."""

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_agent_verifier import cause, edge, fault, other, rejection

from nightshift_agent.reader import (
    REVIEW,
    Judgement,
    NewConfidence,
    Review,
    apply_review,
    claims_and_evidence,
    read_review,
)
from nightshift_agent.tools import InvalidArguments
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory, Verdict
from nightshift_telemetry.answer import estimate_tokens

TWO = fault(
    [cause(), cause("postgres", component_kind="database", confidence=0.3)],
    [edge("inventory", "checkout"), edge("checkout", "gateway")],
)


def review(judgement: str = "weakened", **confidences: float) -> Review:
    return Review(
        judgement=Judgement(judgement),
        confidences=tuple(
            NewConfidence(rank=int(rank[1:]), confidence=value)
            for rank, value in confidences.items()
        ),
        reasons=("ev_001 shows less.",),
    )


def test_it_can_lower_a_confidence() -> None:
    after = apply_review(TWO, review(r1=0.5))
    assert [cause.confidence for cause in after.root_causes] == [0.5, 0.3]
    assert after.verdict is Verdict.FAULT


def test_it_can_never_raise_one() -> None:
    after = apply_review(TWO, review("supported", r1=1.0, r2=0.9))
    assert after == TWO


def test_it_can_force_insufficient_evidence() -> None:
    for before in (TWO, other("no_fault", rejection("ev_002"))):
        after = apply_review(before, review("refuted"))
        assert after.verdict is Verdict.INSUFFICIENT_EVIDENCE
        assert (after.root_causes, after.propagation) == ((), ())
        assert after.proposed_actions == ()
        assert after.unknowns[-1] == "Second reader: ev_001 shows less."
        assert after.rejected_hypotheses == before.rejected_hypotheses


def test_full_unknowns_still_get_the_reason() -> None:
    before = TWO.model_copy(update={"unknowns": ("x",) * 10})
    after = apply_review(before, review("refuted"))
    assert len(after.unknowns) == 10
    assert after.unknowns[-1].startswith("Second reader")
    long = Review(judgement=Judgement.REFUTED, confidences=(), reasons=("y" * 400,))
    assert len(apply_review(TWO, long).unknowns[-1]) == 400


REVIEWS = st.builds(
    Review,
    judgement=st.sampled_from(Judgement),
    confidences=st.lists(
        st.builds(NewConfidence, rank=st.integers(1, 5), confidence=st.floats(0, 1)),
        max_size=5,
    ).map(tuple),
    reasons=st.lists(st.text(min_size=1, max_size=400), max_size=3).map(tuple),
)


@given(REVIEWS)
def test_it_never_adds_anything(found: Review) -> None:
    after = apply_review(TWO, found)
    Diagnosis.model_validate_json(after.model_dump_json(by_alias=True))
    assert after.verdict in (TWO.verdict, Verdict.INSUFFICIENT_EVIDENCE)
    kept = {cause.rank: cause for cause in TWO.root_causes}
    for cause_after in after.root_causes:
        before = kept[cause_after.rank]
        assert cause_after.confidence <= before.confidence
        same = cause_after.model_copy(update={"confidence": before.confidence})
        assert same == before
    assert set(after.propagation) <= set(TWO.propagation)
    assert set(after.rejected_hypotheses) <= set(TWO.rejected_hypotheses)
    assert set(after.proposed_actions or ()) <= set(TWO.proposed_actions)


def test_its_answer_has_no_place_for_a_cause() -> None:
    text = json.dumps(REVIEW.parameters)
    for names in (ComponentId, FaultCategory):
        assert not any(f'"{name.value}"' in text for name in names)
    with pytest.raises(InvalidArguments, match="root_causes"):
        read_review(
            {"judgement": "weakened", "confidences": [], "reasons": [],
             "root_causes": []}
        )  # fmt: skip


RESULT: dict[str, Any] = {"tool": "query_metric", "arguments": {}, "result": {"a": 1}}


def test_it_sees_only_claims_and_cited_results() -> None:
    results = {"ev_001": RESULT, "ev_002": {**RESULT, "result": "not cited"}}
    shown = json.loads(claims_and_evidence(TWO, results))
    assert shown.keys() == {"claims", "evidence", "evidence_left_out"}
    assert shown["claims"].keys() == {
        "verdict", "root_causes", "propagation", "rejected_hypotheses",
    }  # fmt: skip
    assert shown["evidence"] == [{"evidence_id": "ev_001", **RESULT}]
    assert shown["evidence_left_out"] == []


def test_too_much_evidence_is_left_out_openly() -> None:
    ids = [f"ev_{n:03}" for n in range(1, 21)]
    before = fault([cause(evidence_ids=ids)])
    big = {**RESULT, "result": "word " * 900}
    text = claims_and_evidence(before, dict.fromkeys(ids, big))
    shown = json.loads(text)
    assert estimate_tokens(text) < 23_000
    left_out = shown["evidence_left_out"]
    assert 0 < len(left_out) < 20
    assert [e["evidence_id"] for e in shown["evidence"]] + left_out == ids
