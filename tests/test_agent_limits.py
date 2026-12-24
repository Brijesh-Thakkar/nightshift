"""Whole runs never pass a limit, whatever the model and the provider do (PRD 6.3)."""

import math

from agent_script import (
    CHANGES,
    LEDGER,
    MEASURE,
    Script,
    Turn,
    ask,
    fake_gateway,
    is_review,
    new_toolbox,
    requests_of,
    review,
    submit,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.fake import answer
from nightshift_agent.gateway.messages import Ending, Reply, Request
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import Stop
from nightshift_agent.store import MemoryStore
from nightshift_telemetry.answer import estimate_tokens

QUERIES = [LEDGER, CHANGES, MEASURE, submit(), ("nonsense", {})]


def honest(request: Request, turn: Reply, share: float) -> Reply:
    """Report the tokens a provider would: at most what was sent and allowed."""
    prompt = max(1, int(estimate_tokens(request.model_dump_json()) * 0.5))
    output = max(1, math.floor(request.max_output * share))
    tokens = turn.tokens.model_copy(update={"input": prompt, "output": output})
    return turn.model_copy(update={"tokens": tokens})


TURNS = st.one_of(
    st.lists(st.sampled_from(QUERIES), min_size=1, max_size=12).map(
        lambda calls: ask(*calls)
    ),
    st.sampled_from(
        [
            answer("Hm."),
            answer(ending=Ending.CUT_OFF),
            answer(ending=Ending.UNUSABLE),
            review("weakened", 0.2),
        ]
    ),
    st.builds(
        CallFailed,
        problem=st.just("HTTP 500 error"),
        retry=st.just(True),
        maybe_charged=st.booleans(),
    ),
)
LIMITS = st.builds(
    Limits,
    turns=st.integers(1, 18),
    tool_calls=st.integers(3, 40),
    input_tokens=st.integers(20_000, 500_000),
    output_tokens=st.integers(1_000, 15_000),
    wall_seconds=st.integers(40, 300),
    cost_nano=st.integers(1_000_000, 100_000_000),
)


@settings(max_examples=80, deadline=None)
@given(
    turns=st.lists(st.tuples(TURNS, st.floats(0, 1), st.floats(0, 60)), max_size=30),
    limits=LIMITS,
)
def test_no_run_passes_a_limit(
    turns: list[tuple[Turn, float, float]], limits: Limits
) -> None:
    now, count = 0.0, 0

    def reply(request: Request) -> Reply | CallFailed:
        nonlocal now, count
        assert now < limits.wall_seconds, "a call started after the time was over"
        turn, share, seconds = turns[count] if count < len(turns) else (
            ask(MEASURE), 1.0, 1.0,
        )  # fmt: skip
        count += 1
        now += seconds
        if isinstance(turn, CallFailed):
            return turn
        assert isinstance(turn, Reply)
        return honest(request, turn, share)

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    gateway = fake_gateway(reply)
    result = investigate(
        NIGHTSHIFT, gateway, new_toolbox(), MemoryStore(), "run-1",
        limits=limits, clock=lambda: now, sleep=sleep,
    )  # fmt: skip
    spent = result.spent
    assert spent.input_tokens <= limits.input_tokens
    assert spent.output_tokens <= limits.output_tokens
    assert spent.tool_calls <= limits.tool_calls
    assert spent.cost_nano <= limits.cost_nano
    extra = limits.reader_turns + limits.spare_turns
    assert spent.turns <= limits.turns + extra
    # No request may start without room for it.
    for request in requests_of(gateway):
        assert request.max_output <= limits.output_tokens
        if not is_review(request):
            assert request.max_output >= 1
    # The records agree with the budget.
    charged = sum(call.cost_nano for call in result.calls)
    assert charged <= spent.cost_nano


def test_a_full_house_of_parallel_calls_ends_at_the_limit() -> None:
    """12 calls a turn: 3 turns fit into 40 with the two of triage, 4 don't."""
    gateway = fake_gateway(Script([ask(*[MEASURE] * 12)]))
    result = investigate(
        NIGHTSHIFT, gateway, new_toolbox(), MemoryStore(), "run-1",
        clock=lambda: 0.0,
    )  # fmt: skip
    assert (result.stop, result.detail) == (Stop.BUDGET_EXHAUSTED, "tool_calls")
    assert result.spent.tool_calls == 2 + 36
