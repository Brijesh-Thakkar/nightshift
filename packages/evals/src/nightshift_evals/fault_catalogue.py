"""What each fault ID means (PRD section 5.2).

This stays in packages/evals, which the agent can't import. The agent may know the
broad families, but not the list of types or which ones are held out.
"""

from dataclasses import dataclass

from nightshift_core.diagnosis import FaultCategory

HELD_OUT = frozenset({"F07", "F16", "F18", "F21"})

_FAMILIES = {
    FaultCategory.RESOURCE: ("F01", "F02", "F03"),
    FaultCategory.NETWORK: ("F04", "F05", "F06", "F07"),
    FaultCategory.CONFIG: ("F08", "F09", "F10", "F11", "F12"),
    FaultCategory.RELEASE: ("F13", "F14", "F15", "F16"),
    FaultCategory.DATA: ("F17", "F18", "F19", "F20"),
    FaultCategory.KUBERNETES: ("F21", "F22", "F23"),
    FaultCategory.EXTERNAL: ("F24",),
}


@dataclass(frozen=True)
class FaultType:
    fault_id: str
    family: FaultCategory
    held_out: bool


FAULTS = {
    fault_id: FaultType(fault_id, family, fault_id in HELD_OUT)
    for family, fault_ids in _FAMILIES.items()
    for fault_id in fault_ids
}
