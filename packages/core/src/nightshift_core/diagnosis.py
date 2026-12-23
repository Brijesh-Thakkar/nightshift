"""The answer format that the agent and every baseline share (PRD Appendix A).

A causal path with evidence for each edge is required because naming the right
service can hide ungrounded reasoning: OpenRCA 2.0, https://arxiv.org/abs/2606.27154.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from nightshift_core.actions import Action
from nightshift_core.components import ComponentId, ComponentKind
from nightshift_core.model import (
    EvidenceId,
    SchemaVersion,
    StrictModel,
    Text,
    UtcTime,
)


class Verdict(StrEnum):
    FAULT = "fault"
    NO_FAULT = "no_fault"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class FaultCategory(StrEnum):
    """Broad on purpose: a finer list would show which types are held out."""

    RESOURCE = "resource"
    NETWORK = "network"
    CONFIG = "config"
    RELEASE = "release"
    DATA = "data"
    KUBERNETES = "kubernetes"
    EXTERNAL = "external"
    OTHER = "other"


class Relation(StrEnum):
    CALLS = "calls"
    READS = "reads"
    WRITES = "writes"
    CONSUMES = "consumes"
    RUNS_ON = "runs_on"
    CONFIGURED_BY = "configured_by"


type EvidenceIds = Annotated[tuple[EvidenceId, ...], Field(max_length=20)]


class RootCause(StrictModel):
    rank: Annotated[int, Field(ge=1, le=5)]
    component_id: ComponentId
    component_kind: ComponentKind
    fault_type: FaultCategory
    mechanism: Text
    onset: UtcTime
    confidence: Annotated[float, Field(ge=0, le=1)]
    evidence_ids: EvidenceIds


class PropagationEdge(StrictModel):
    """The problem spread from `source` to `target`. Every edge needs evidence."""

    source: Annotated[ComponentId, Field(alias="from")]
    target: Annotated[ComponentId, Field(alias="to")]
    relation: Relation
    evidence_ids: Annotated[EvidenceIds, Field(min_length=1)]

    @model_validator(mode="after")
    def _connects_two_components(self) -> Self:
        if self.source is self.target:
            raise ValueError("an edge must connect two different components")
        return self


class RejectedHypothesis(StrictModel):
    component_id: ComponentId
    reason: Text
    evidence_ids: EvidenceIds


class Diagnosis(StrictModel):
    schema_version: SchemaVersion
    verdict: Verdict
    root_causes: Annotated[tuple[RootCause, ...], Field(max_length=5)]
    propagation: Annotated[tuple[PropagationEdge, ...], Field(max_length=20)]
    rejected_hypotheses: Annotated[tuple[RejectedHypothesis, ...], Field(max_length=10)]
    proposed_actions: Annotated[tuple[Action, ...], Field(max_length=5)]
    unknowns: Annotated[tuple[Text, ...], Field(max_length=10)]

    @model_validator(mode="after")
    def _verdict_matches_the_causes(self) -> Self:
        if self.verdict is not Verdict.FAULT:
            if self.root_causes or self.propagation:
                raise ValueError("only a fault verdict may name a cause or a path")
            return self
        if not self.root_causes:
            raise ValueError("a fault verdict needs at least one root cause")
        ranks = [cause.rank for cause in self.root_causes]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("ranks must be 1, 2, 3 and so on, in order")
        named = {(cause.component_id, cause.fault_type) for cause in self.root_causes}
        if len(named) != len(self.root_causes):
            raise ValueError("the same root cause is listed twice")
        return self
