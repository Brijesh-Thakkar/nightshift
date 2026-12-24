"""The reserved cost of a run is really its worst case (LLM-04)."""

from nightshift_agent.budget import Limits
from nightshift_runs import limits


def test_a_run_reserves_what_the_agent_may_spend() -> None:
    assert Limits().cost_nano == limits.RUN_COST_NANO


def test_the_limits_of_the_prd() -> None:
    assert limits.RUNS_PER_VISITOR_HOUR == 3
    assert limits.ACTIVE_RUNS_PER_VISITOR == 1
    assert limits.RUNS_PER_DAY == 15


def test_the_switch_works_within_ten_seconds() -> None:
    """One missed look, a slow answer of two seconds, and still time to stop."""
    assert limits.HEARTBEAT_S + 2 < 10
    assert limits.BLIND_S + 2 < 10
    assert limits.LEASE.total_seconds() > 2 * limits.BLIND_S
