"""No limit from PRD section 6.3 can be passed, whatever the model does."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nightshift_agent.budget import (
    NOTHING,
    Budget,
    BudgetExhausted,
    Keep,
    Limit,
    Limits,
    Role,
)
from nightshift_agent.gateway.messages import Tokens
from nightshift_agent.gateway.prices import Price, Provider

HAIKU = Price(
    provider=Provider.FAKE,
    input_nano=100,
    cache_write_nano=125,
    cache_read_nano=10,
    output_nano=500,
    prompt_limit=100_000,
    source="made up for tests",
)


def budget(price: Price = HAIKU, /, **limits: int) -> Budget:
    return Budget(Limits(**limits), price)


def used(input: int = 0, output: int = 0, read: int = 0, write: int = 0) -> Tokens:
    return Tokens(input=input, cache_read=read, cache_write=write, output=output)


def call(b: Budget, prompt: int, tokens: Tokens, role: Role = Role.INVESTIGATE) -> None:
    b.settle(b.reserve_call(role, prompt), tokens)


def test_the_limits_are_those_of_the_prd() -> None:
    limits = Limits()
    assert (limits.turns, limits.reader_turns, limits.spare_turns) == (18, 1, 1)
    assert limits.tool_calls == 40
    assert limits.input_tokens == 500_000
    assert limits.prompt_tokens == 90_000
    assert limits.output_tokens == 15_000
    assert limits.wall_seconds == 300
    assert limits.cost_nano == 100_000_000  # $0.10


def test_the_worst_case_is_reserved_before_the_call() -> None:
    b = budget()
    held = b.reserve_call(Role.INVESTIGATE, 1000)
    assert held.output_tokens == 4000
    assert held.cost_nano == 1000 * 125 + 4000 * 500
    assert b.committed_cost_nano == held.cost_nano
    b.settle(held, used(input=200, read=700, write=100, output=50))
    assert b.committed_cost_nano == 200 * 100 + 700 * 10 + 100 * 125 + 50 * 500
    assert (b.input_tokens, b.output_tokens, b.turns) == (1000, 50, 1)


def test_the_answer_may_only_be_as_long_as_what_is_left() -> None:
    b = budget(output_tokens=5000)
    call(b, 10, used(input=10, output=3500))
    assert b.reserve_call(Role.INVESTIGATE, 10).output_tokens == 1500


def test_the_answer_may_only_be_as_long_as_the_money_left() -> None:
    b = budget(cost_nano=1_000 * 125 + 2_000 * 500)
    assert b.reserve_call(Role.INVESTIGATE, 1000).output_tokens == 2000


@pytest.mark.parametrize(
    ("limits", "prompt", "limit"),
    [
        ({"prompt_tokens": 999}, 1000, Limit.PROMPT_TOKENS),
        ({"input_tokens": 999}, 1000, Limit.INPUT_TOKENS),
        ({"output_tokens": 999}, 1000, Limit.OUTPUT_TOKENS),
        ({"cost_nano": 1000 * 125 + 999 * 500}, 1000, Limit.COST),
        ({"cost_nano": 5}, 1000, Limit.COST),
        ({"turns": 0}, 1000, Limit.TURNS),
    ],
)
def test_a_call_that_does_not_fit_is_refused(
    limits: dict[str, int], prompt: int, limit: Limit
) -> None:
    b = budget(**limits)
    with pytest.raises(BudgetExhausted) as error:
        b.reserve_call(Role.INVESTIGATE, prompt)
    assert error.value.limit is limit
    assert b.committed_cost_nano == 0


def test_a_price_that_ends_earlier_lowers_the_prompt_limit() -> None:
    b = budget(HAIKU.model_copy(update={"prompt_limit": 500}))
    with pytest.raises(BudgetExhausted, match="prompt_tokens"):
        b.reserve_call(Role.INVESTIGATE, 501)


def test_time_is_checked_before_a_call() -> None:
    b = budget(wall_seconds=100)
    b.advance(99.5)
    assert b.seconds_left() == 0.5
    b.reserve_call(Role.INVESTIGATE, 1)
    b.advance(100.0)
    with pytest.raises(BudgetExhausted, match="wall_seconds"):
        b.reserve_call(Role.INVESTIGATE, 1)
    b.advance(3.0)  # Time never runs backwards.
    assert b.seconds_left() == 0


def test_room_is_kept_for_the_second_reader() -> None:
    keep = Keep(input_tokens=400, output_tokens=1000, seconds=20)
    b = budget(input_tokens=1000, output_tokens=3000, wall_seconds=100)
    assert b.reserve_call(Role.INVESTIGATE, 600, keep).output_tokens == 2000
    b = budget(input_tokens=1000)
    with pytest.raises(BudgetExhausted, match="input_tokens"):
        b.reserve_call(Role.INVESTIGATE, 601, keep)
    b.reserve_call(Role.SECOND_READ, 601, NOTHING)
    b = budget(wall_seconds=100)
    b.advance(80)
    with pytest.raises(BudgetExhausted, match="wall_seconds"):
        b.reserve_call(Role.INVESTIGATE, 1, keep)


def test_the_money_for_the_second_reader_is_kept_too() -> None:
    keep = Keep(input_tokens=1000, output_tokens=1000, seconds=0)
    kept = 1000 * 125 + 1000 * 500
    b = budget(cost_nano=kept + 100 * 125 + 1200 * 500)
    assert b.reserve_call(Role.INVESTIGATE, 100, keep).output_tokens == 1200


def test_the_reader_has_one_turn_and_one_spare() -> None:
    b = budget(turns=1)
    call(b, 1, used())
    with pytest.raises(BudgetExhausted, match="turns"):
        b.reserve_call(Role.INVESTIGATE, 1)
    call(b, 1, used(), Role.SECOND_READ)
    call(b, 1, used(), Role.SECOND_READ)
    with pytest.raises(BudgetExhausted, match="turns"):
        b.reserve_call(Role.SECOND_READ, 1)


def test_a_failed_call_gives_everything_back() -> None:
    b = budget(turns=1)
    b.release(b.reserve_call(Role.INVESTIGATE, 1000))
    assert (b.committed_cost_nano, b.turns, b.input_tokens) == (0, 0, 0)
    b.reserve_call(Role.INVESTIGATE, 1000)


def test_a_lost_call_counts_as_paid_but_not_as_a_turn() -> None:
    b = budget()
    held = b.reserve_call(Role.INVESTIGATE, 1000)
    b.forfeit(held)
    assert b.committed_cost_nano == held.cost_nano
    assert (b.input_tokens, b.output_tokens, b.turns) == (1000, 4000, 0)


def test_tool_calls_are_reserved_together() -> None:
    b = budget(tool_calls=5)
    b.reserve_tools(3)
    with pytest.raises(BudgetExhausted, match="tool_calls"):
        b.reserve_tools(3)
    assert b.tool_calls == 3
    b.reserve_tools(2)


def test_a_provider_that_reports_more_than_was_reserved_ends_the_run() -> None:
    b = budget(input_tokens=2000)
    call(b, 100, used(input=150))  # A wrong estimate that still fits is only counted.
    assert b.input_tokens == 150
    held = b.reserve_call(Role.INVESTIGATE, 100)
    with pytest.raises(BudgetExhausted, match="input_tokens"):
        b.settle(held, used(input=5000))
    assert b.input_tokens == 5150  # Never hidden.


@pytest.mark.parametrize(
    ("tokens", "limits", "limit"),
    [
        (used(output=900), {"output_tokens": 1000}, Limit.OUTPUT_TOKENS),
        (used(output=4000), {"cost_nano": 2_400_000}, Limit.COST),
        (used(input=800), {"input_tokens": 1000}, Limit.INPUT_TOKENS),
        (used(input=800), {"prompt_tokens": 1000}, Limit.PROMPT_TOKENS),
    ],
)
def test_near_a_limit_at_80_percent(
    tokens: Tokens, limits: dict[str, int], limit: Limit
) -> None:
    b = budget(**limits)
    assert b.near() == ()
    call(b, 1000 if limit is not Limit.COST else 10, tokens)
    assert limit in b.near()


def test_near_the_other_limits() -> None:
    b = budget(turns=5, tool_calls=10, wall_seconds=100)
    b.reserve_tools(7)
    b.advance(79)
    for _ in range(3):
        call(b, 1, used())
    assert b.near() == ()
    call(b, 1, used())
    b.reserve_tools(1)
    b.advance(80)
    assert b.near() == (Limit.TURNS, Limit.TOOL_CALLS, Limit.WALL_SECONDS)


STEPS = st.lists(
    st.one_of(
        st.tuples(
            st.just("call"),
            st.integers(0, 120_000),
            st.integers(0, 100),
            st.integers(0, 100),
        ),
        st.tuples(st.just("lost"), st.integers(0, 120_000)),
        st.tuples(st.just("failed"), st.integers(0, 120_000)),
        st.tuples(st.just("reader"), st.integers(0, 120_000)),
        st.tuples(st.just("tools"), st.integers(1, 30)),
        st.tuples(st.just("time"), st.floats(0, 100)),
    ),
    max_size=80,
)


@given(STEPS)
def test_no_limit_is_ever_passed(steps: list[tuple[str, int, int, int]]) -> None:
    """Every provider that keeps to the reserved size, with parallel tool calls."""
    limits = Limits()
    b = Budget(limits, HAIKU)
    spent, turns, tools, clock = 0, 0, 0, 0.0
    for name, size, *shares in steps:
        try:
            if name == "tools":
                b.reserve_tools(size)
                tools += size
            elif name == "time":
                clock += size
                b.advance(clock)
            else:
                role = Role.SECOND_READ if name == "reader" else Role.INVESTIGATE
                held = b.reserve_call(role, size)
                assert clock < limits.wall_seconds
                assert size <= limits.prompt_tokens
                if name == "lost":
                    b.forfeit(held)
                    spent += held.cost_nano
                elif name == "failed":
                    b.release(held)
                else:
                    in_share, out_share = shares or (100, 100)
                    tokens = used(
                        write=size * in_share // 100,
                        output=held.output_tokens * out_share // 100,
                    )
                    b.settle(held, tokens)
                    spent += tokens.cache_write * 125 + tokens.output * 500
                    turns += 1
        except BudgetExhausted:
            pass
        assert b.committed_cost_nano == spent <= limits.cost_nano
        assert b.input_tokens <= limits.input_tokens
        assert b.output_tokens <= limits.output_tokens
        assert turns <= limits.turns + limits.reader_turns + limits.spare_turns
        assert b.tool_calls == tools <= limits.tool_calls
