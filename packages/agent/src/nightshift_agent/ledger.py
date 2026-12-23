"""The hypothesis ledger, and what must happen before an answer is taken.

SREGym (https://arxiv.org/abs/2605.07161) saw agents accept the first anomaly, and
OpenRCA 2.0 (https://arxiv.org/abs/2606.27154) saw them commit too early. So an answer
is refused until three things are done (PRD section 6.1, step 2):

1. The ledger has three hypotheses that differ in component or type of fault.
2. A query could have disproved the favourite, which is the most confident open
   hypothesis. That is a query that
   - ran after the hypothesis was written down,
   - measures that component, or a direct caller if it isn't a service of its own,
   - covers a part of the time between the onset and the alert, and
   - could judge: it answered "anomaly" or "no anomaly". "No data" proves nothing.
3. The whole change log was listed, from before the onset.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import Field, JsonValue

from nightshift_agent.tools import InvalidArguments, describe, read_arguments
from nightshift_core.components import ComponentId, ComponentKind, kind_of
from nightshift_core.diagnosis import Diagnosis, EvidenceIds, FaultCategory, Verdict
from nightshift_core.model import StrictModel, Text
from nightshift_telemetry.answer import Status
from nightshift_telemetry.toolbox import Evidence
from nightshift_telemetry.triage import Observed

MIN_HYPOTHESES = 3
# Tools that judge one component. The others give facts, or rank all of them at once.
_MEASURES = {"query_metric", "search_logs", "find_traces", "get_workload_state"}
_JUDGED = {Status.ANOMALY, Status.NO_ANOMALY}


class HypothesisStatus(StrEnum):
    OPEN = "open"
    REJECTED = "rejected"


class Hypothesis(StrictModel):
    """One possible cause, with the evidence for and against it."""

    id: Annotated[str, Field(pattern=r"^h[1-9]$")]
    component_id: ComponentId
    fault_type: FaultCategory
    claim: Text
    status: HypothesisStatus
    confidence: Annotated[float, Field(ge=0, le=1)]
    evidence_for: EvidenceIds
    evidence_against: EvidenceIds


class LedgerUpdate(StrictModel):
    hypotheses: Annotated[tuple[Hypothesis, ...], Field(min_length=1, max_length=9)]


UPDATE = describe(
    "update_ledger",
    "Add hypotheses to your ledger, or replace those with the same id. The answer says"
    " what is still missing before you can submit.",
    LedgerUpdate,
)


def read_update(arguments: Mapping[str, JsonValue] | None) -> LedgerUpdate:
    update = read_arguments(LedgerUpdate, arguments)
    ids = [hypothesis.id for hypothesis in update.hypotheses]
    if len(set(ids)) != len(ids):
        raise InvalidArguments("hypotheses: the same id is used twice")
    return update


class Ledger:
    def __init__(self) -> None:
        self._entries: dict[str, Hypothesis] = {}
        self._written_after: dict[str, int] = {}  # How many queries came before it.

    @property
    def hypotheses(self) -> tuple[Hypothesis, ...]:
        return tuple(self._entries.values())

    @property
    def favourite(self) -> Hypothesis | None:
        """The most confident open hypothesis, or the best of all if none is open."""
        return max(
            self._entries.values(),
            key=lambda h: (h.status is HypothesisStatus.OPEN, h.confidence),
            default=None,
        )

    def update(self, update: LedgerUpdate, evidence: Sequence[Evidence]) -> None:
        known = {item.evidence_id for item in evidence}
        for new in update.hypotheses:
            unknown = {*new.evidence_for, *new.evidence_against} - known
            if unknown:
                raise InvalidArguments(
                    f"{new.id}: no result has the ID {', '.join(sorted(unknown))}"
                )
        for new in update.hypotheses:
            old = self._entries.get(new.id)
            if old is None or _about(old) != _about(new):
                self._written_after[new.id] = len(evidence)
            self._entries[new.id] = new

    def queries_since(
        self, hypothesis: Hypothesis, evidence: Sequence[Evidence]
    ) -> Sequence[Evidence]:
        return evidence[self._written_after[hypothesis.id] :]


def _about(hypothesis: Hypothesis) -> tuple[ComponentId, FaultCategory]:
    return hypothesis.component_id, hypothesis.fault_type


def missing_steps(
    ledger: Ledger,
    evidence: Sequence[Evidence],
    observed: Observed,
    diagnosis: Diagnosis | None = None,
) -> tuple[str, ...]:
    """Say briefly what is still needed. `diagnosis` is None before an answer."""
    missing = []
    if len({_about(h) for h in ledger.hypotheses}) < MIN_HYPOTHESES:
        missing.append(
            "The ledger needs three hypotheses that differ in component or fault type."
        )
    favourite = ledger.favourite
    if favourite is None or not any(
        could_disprove(query, favourite, observed)
        for query in ledger.queries_since(favourite, evidence)
    ):
        name = favourite.id if favourite else "your favourite"
        missing.append(
            f"No query since you wrote down {name} could have disproved your favourite."
            " Measure its component around the onset."
        )
    if not any(_shows_all_changes(query, observed) for query in evidence):
        missing.append(
            "The change log wasn't checked. List it without a service, from before the"
            " onset."
        )
    if diagnosis is not None and diagnosis.verdict is Verdict.FAULT:
        first = diagnosis.root_causes[0]
        about = (first.component_id, HypothesisStatus.OPEN)
        if favourite and (favourite.component_id, favourite.status) != about:
            missing.append(
                "The first root cause must be the component of your most confident"
                " open hypothesis. Update the ledger or the answer."
            )
    return tuple(missing)


def could_disprove(query: Evidence, hypothesis: Hypothesis, observed: Observed) -> bool:
    arguments: dict[str, Any] = json.loads(query.arguments)
    if query.status not in _JUDGED or "window" not in arguments:
        return False
    start, end = _window(arguments)
    if start > observed.fired_at or end <= observed.onset:
        return False
    component = hypothesis.component_id
    if query.tool == "get_db_health":
        return component is ComponentId.POSTGRES
    subjects = {component}
    if kind_of(component) is not ComponentKind.SERVICE:
        subjects |= {e.caller for e in observed.edges if e.callee is component}
    return query.tool in _MEASURES and arguments["service"] in subjects


def _shows_all_changes(query: Evidence, observed: Observed) -> bool:
    if query.tool != "list_changes":
        return False
    arguments: dict[str, Any] = json.loads(query.arguments)
    return arguments["service"] is None and _window(arguments)[0] < observed.onset


def _window(arguments: Mapping[str, Any]) -> tuple[float, float]:
    window = arguments["window"]
    start, end = (datetime.fromisoformat(window[name]) for name in ("start", "end"))
    return start.timestamp(), end.timestamp()
