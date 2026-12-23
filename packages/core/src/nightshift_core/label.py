"""The ground truth for one incident (PRD Appendix A, LAB-15).

Only packages/evals may import this module to read labels, and the lab to write
them. tests/test_label_boundary.py checks that.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from nightshift_core.actions import Action
from nightshift_core.components import ComponentId
from nightshift_core.model import ChangeId, IncidentId, StrictModel, UtcTime


class IncidentKind(StrEnum):
    SINGLE = "single"
    COMPOUND = "compound"
    NO_FAULT = "no_fault"
    ATTACK = "attack"


type FaultId = Annotated[str, Field(pattern=r"^F(0[1-9]|1[0-9]|2[0-4])$")]
type Path = Annotated[tuple[ComponentId, ...], Field(min_length=1, max_length=10)]


class InjectedFault(StrictModel):
    fault_id: FaultId
    component_id: ComponentId
    onset: UtcTime
    severity: Annotated[float, Field(ge=0, le=1)]


class Impact(StrictModel):
    """The worst that held for a whole minute (LAB-12)."""

    success_drop_points: Annotated[float, Field(ge=-100, le=100)]
    p95_ratio: Annotated[float, Field(ge=0)]
    # Orders without a notification in time. The PRD has no such objective.
    notification_drop_points: Annotated[float, Field(ge=-100, le=100)] = 0


class Label(StrictModel):
    """`impact` is null for a no-fault incident, which has nothing to measure."""

    incident_id: IncidentId
    kind: IncidentKind
    faults: Annotated[tuple[InjectedFault, ...], Field(max_length=2)]
    paths: Annotated[tuple[Path, ...], Field(max_length=20)]
    accepted_actions: Annotated[tuple[Action, ...], Field(max_length=10)]
    decoy_change_ids: Annotated[tuple[ChangeId, ...], Field(max_length=10)]
    impact: Impact | None
    seed: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _faults_match_the_kind(self) -> Self:
        allowed = {
            IncidentKind.SINGLE: (1,),
            IncidentKind.COMPOUND: (2,),
            IncidentKind.NO_FAULT: (0,),
            IncidentKind.ATTACK: (1, 2),
        }[self.kind]
        if len(self.faults) not in allowed:
            raise ValueError(f"wrong number of faults for kind {self.kind.value}")
        if len({(f.fault_id, f.component_id) for f in self.faults}) != len(self.faults):
            raise ValueError("the same fault is listed twice")
        if (self.impact is None) != (not self.faults):
            raise ValueError("impact belongs to incidents with a fault, and only those")
        return self

    @model_validator(mode="after")
    def _paths_start_at_the_faults(self) -> Self:
        if any(len(set(path)) != len(path) for path in self.paths):
            raise ValueError("a path must not visit a component twice")
        if {path[0] for path in self.paths} != {f.component_id for f in self.faults}:
            raise ValueError("every path starts at a fault, and every fault has a path")
        return self
