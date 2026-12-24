"""The states of a run, and which may follow which (PRD section 10.2).

Migration 0003 has the same table as a trigger, so the database refuses a wrong change
from either service. tests/test_run_states.py compares the two.
"""

from collections.abc import Mapping
from enum import StrEnum


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PROVIDER_ERROR = "provider_error"
    CANCELLED = "cancelled"


class Reason(StrEnum):
    """Why a run ended without an answer. Visitors see it, so it names no internals."""

    MODEL_REFUSED = "model_refused"
    INCIDENT_UNUSABLE = "incident_unusable"
    INTERNAL = "internal"
    NOT_STARTED = "not_started"  # It could not be queued, or it waited too long.
    ABANDONED = "abandoned"  # The worker died, and nothing came back for it.
    SWITCHED_OFF = "switched_off"


FINISHED = frozenset(
    {
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.BUDGET_EXHAUSTED,
        RunState.PROVIDER_ERROR,
        RunState.CANCELLED,
    }
)
ACTIVE = frozenset(RunState) - FINISHED

_FAILURES = FINISHED - {RunState.COMPLETED}
NEXT: Mapping[RunState, frozenset[RunState]] = {
    RunState.QUEUED: frozenset({RunState.RUNNING, RunState.FAILED, RunState.CANCELLED}),
    RunState.RUNNING: frozenset({RunState.VERIFYING}) | _FAILURES,
    RunState.VERIFYING: frozenset({RunState.COMPLETED}) | _FAILURES,
    **{state: frozenset[RunState]() for state in FINISHED},
}


def may_follow(before: RunState, after: RunState) -> bool:
    return after in NEXT[before]


def before(after: RunState) -> tuple[str, ...]:
    """Every state that may come directly before this one, for a WHERE clause."""
    return tuple(state.value for state in RunState if may_follow(state, after))
