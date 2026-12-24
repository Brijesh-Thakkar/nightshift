"""The states of a run change only as PRD section 10.2 says."""

from hypothesis import given
from hypothesis import strategies as st

from nightshift_runs.states import ACTIVE, FINISHED, NEXT, RunState, before, may_follow

STATES = st.sampled_from(RunState)


@given(st.lists(STATES, max_size=30))
def test_no_sequence_of_wishes_leaves_the_graph(wishes: list[RunState]) -> None:
    state, seen = RunState.QUEUED, [RunState.QUEUED]
    for wish in wishes:
        if may_follow(state, wish):
            state = wish
            seen.append(state)
    # Nothing repeats, so a run always ends. An answer was always verified first.
    assert len(set(seen)) == len(seen) <= 4
    assert all(item in ACTIVE for item in seen[:-1])
    if state is RunState.COMPLETED:
        assert seen == [
            RunState.QUEUED,
            RunState.RUNNING,
            RunState.VERIFYING,
            RunState.COMPLETED,
        ]


@given(STATES, STATES)
def test_nothing_follows_an_end_and_every_other_state_can_end(
    first: RunState, second: RunState
) -> None:
    if first in FINISHED:
        assert not may_follow(first, second)
    else:
        assert may_follow(first, RunState.CANCELLED)
        assert may_follow(first, RunState.FAILED)
    assert not may_follow(first, first)
    assert not may_follow(first, RunState.QUEUED)
    assert (first.value in before(second)) is may_follow(first, second)


def test_every_state_has_an_entry() -> None:
    assert set(NEXT) == set(RunState)
