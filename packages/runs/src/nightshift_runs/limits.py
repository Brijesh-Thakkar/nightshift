"""What public runs may use (SEC-29, LLM-04). The database enforces all of it."""

from datetime import timedelta

RUNS_PER_VISITOR_HOUR = 3
ACTIVE_RUNS_PER_VISITOR = 1
RUNS_PER_DAY = 15  # Of all visitors together, in a UTC day.

# Money is counted in billionths of a dollar. The agent stops a run at this cost, so it
# is the worst case. tests/test_run_limits.py compares it with the agent's own limit.
RUN_COST_NANO = 100_000_000
DAILY_BUDGET_NANO = 1_000_000_000

# The most requests to the model that one run may make. It has 20 turns, so this leaves
# ten for retries and restarts. The API sets them aside, and the worker stops there.
RUN_REQUESTS = 30

# A lease is renewed every few seconds. After a crash, somebody else may go on when it
# ends. Cloud Tasks waits longer than this before it tries again (infra/worker.tf).
LEASE = timedelta(seconds=60)
HEARTBEAT_S = 3.0
# The off switch must work within 10 seconds (SEC-31). A worker that hasn't been able
# to read it for this long stops too, because it can't know.
BLIND_S = 7.0
