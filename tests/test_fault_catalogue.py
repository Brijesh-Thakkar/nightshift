"""The 24 types of problem agree with the PRD, the scoring code and the label schema."""

from datetime import UTC, datetime

import pytest

from nightshift_core.actions import ActionName
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import FaultCategory
from nightshift_core.label import Impact, IncidentKind, InjectedFault, Label
from nightshift_evals.fault_catalogue import FAULTS, HELD_OUT
from nightshift_faults.catalogue import TYPES, Cause
from nightshift_faults.operations import Operation, Recorded, Release, SetProvider
from nightshift_faults.releases import PATCHES

FAMILY = {fault_id: item.family for fault_id, item in FAULTS.items()}
# The column "Accepted fix" of PRD section 5.2.
FIXES = {
    ActionName.ROLLBACK_DEPLOYMENT: "F01 F02 F13 F14 F15 F16 F21 F22",
    ActionName.RAISE_RESOURCE_LIMIT: "F01",
    ActionName.REVERT_CONFIG: "F03 F07 F08 F09 F10 F11 F20 F23",
    ActionName.ESCALATE: "F04 F05 F06 F24",
    ActionName.SET_FEATURE_FLAG: "F12 F24",
    ActionName.CREATE_APPROVED_INDEX: "F17",
    ActionName.END_LONG_TRANSACTIONS: "F18",
    ActionName.QUARANTINE_MESSAGE: "F19",
}
CAUSES = [
    item.cause(target, severity, gradual)
    for item in TYPES.values()
    for target in item.targets
    for severity in (0.0, 0.5, 1.0)
    for gradual in ((False, True) if item.gradual else (False,))
]


def steps(cause: Cause) -> list[Operation]:
    return [operation for level in cause.levels for operation in level]


def test_there_are_the_24_types_and_the_same_ones_are_held_out() -> None:
    assert set(TYPES) == set(FAULTS)
    assert {name for name, item in TYPES.items() if item.held_out} == HELD_OUT


def test_the_accepted_fixes_are_the_ones_from_the_prd() -> None:
    for fault_id in TYPES:
        wanted = {name for name, listed in FIXES.items() if fault_id in listed.split()}
        for cause in CAUSES:
            if cause.fault_id == fault_id:
                assert {action.action for action in cause.accepted} == wanted, fault_id
                assert cause.fix


@pytest.mark.parametrize(
    "cause", CAUSES, ids=lambda c: f"{c.fault_id}-{c.target}-{c.severity}"
)
def test_every_cause_makes_a_valid_label(cause: Cause) -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    label = Label(
        incident_id="inc_0001",
        kind=IncidentKind.SINGLE,
        faults=(
            InjectedFault(
                fault_id=cause.fault_id,
                component_id=cause.target,
                onset=now,
                severity=cause.severity,
            ),
        ),
        paths=cause.paths,
        accepted_actions=cause.accepted,
        decoy_change_ids=(),
        impact=Impact(success_drop_points=5, p95_ratio=1),
        seed=0,
    )
    ends = {ComponentId.GATEWAY, ComponentId.NOTIFIER}
    assert {path[-1] for path in label.paths} <= ends
    assert cause.target in cause.involved


@pytest.mark.parametrize("cause", CAUSES, ids=lambda c: f"{c.fault_id}-{c.target}")
def test_people_leave_a_trace_in_the_change_log_and_accidents_do_not(
    cause: Cause,
) -> None:
    recorded = [step for step in steps(cause) if isinstance(step, Recorded)]
    changed_by_people = {
        FaultCategory.CONFIG, FaultCategory.RELEASE, FaultCategory.KUBERNETES,
    }  # fmt: skip
    if FAMILY[cause.fault_id] in changed_by_people:
        assert recorded
    if cause.fault_id in {"F04", "F05", "F06", "F18", "F19", "F24"}:
        assert not recorded


def test_every_patch_is_used_and_fits_its_service() -> None:
    used = set()
    for cause in CAUSES:
        for step in steps(cause):
            if isinstance(step, Release) and step.patch:
                used.add(step.patch)
                assert PATCHES[step.patch].service in (None, step.service)
    # The flag's broken path is released before the recording starts.
    assert used == set(PATCHES) - {"queue-mark"}


def test_a_gradual_onset_gets_worse_in_steps() -> None:
    gradual = TYPES["F24"].cause(ComponentId.PAYMENT_PROVIDER, 1.0, True)
    times = [s.response_ms for s in steps(gradual) if isinstance(s, SetProvider)]
    assert times == [1500, 3000, 4500, 6000]


def test_what_makes_no_sense_is_refused() -> None:
    with pytest.raises(ValueError, match="can't happen"):
        TYPES["F24"].cause(ComponentId.CART, 0.5, False)
    with pytest.raises(ValueError, match="0 to 1"):
        TYPES["F24"].cause(ComponentId.PAYMENT_PROVIDER, 1.5, False)
    with pytest.raises(ValueError, match="sudden"):
        TYPES["F19"].cause(ComponentId.NOTIFIER, 0.5, True)
