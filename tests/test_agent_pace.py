"""Requests keep the limits of a minute, and waiting counts as work."""

import pytest
from agent_script import Script, fake_gateway, new_toolbox, requests_of
from hypothesis import given
from hypothesis import strategies as st
from test_agent_resume import READER, TURNS

from nightshift_agent.budget import Limits, Reservation
from nightshift_agent.gateway.gateway import Attempt, Gateway
from nightshift_agent.gateway.messages import Request
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.pace import (
    WINDOW_S,
    Booked,
    LocalPace,
    NoRequestsLeft,
    Pace,
    next_turn,
)
from nightshift_agent.steps import RunResult, Stop
from nightshift_agent.store import MemoryStore

REQUESTS, TOKENS = 4, 1000


@given(st.lists(st.tuples(st.floats(0, 40), st.integers(0, 1200)), max_size=40))
def test_no_minute_ever_has_too_much(wishes: list[tuple[float, int]]) -> None:
    booked: list[Booked] = []
    now = 0.0
    for pause, tokens in wishes:
        now += pause
        turn = next_turn(booked, now, tokens, requests=REQUESTS, tokens=TOKENS)
        assert turn >= now
        booked.append(Booked(turn, tokens))
    for last in booked:
        window = [b for b in booked if last.at - 60 <= b.at <= last.at]
        assert len(window) <= REQUESTS
        assert len(window) == 1 or sum(b.input_tokens for b in window) <= TOKENS


def test_nobody_waits_without_a_reason() -> None:
    pace = LocalPace(2, 1000, clock=lambda: 0.0)
    assert [pace(1), pace(1), pace(1), pace(1), pace(1)] == [
        0, 0, WINDOW_S, WINDOW_S, 2 * WINDOW_S,
    ]  # fmt: skip


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


def run(pace: Pace, clock: Clock) -> tuple[RunResult, int]:
    gateway = fake_gateway(Script(TURNS, READER))
    result = investigate(
        NIGHTSHIFT, gateway, new_toolbox(), MemoryStore(), "run-1",
        pace=pace, clock=clock, sleep=clock.sleep,
    )  # fmt: skip
    return result, len(requests_of(gateway))


def test_waiting_counts_against_the_five_minutes() -> None:
    clock = Clock()
    result, made = run(lambda tokens: 20.0, clock)
    assert result.stop is Stop.ANSWERED
    assert clock.waits == [20.0] * made
    assert result.spent.seconds == 20.0 * made


def test_a_call_gets_only_the_time_that_is_left_after_its_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed: list[float] = []
    attempt = Gateway.attempt

    def spy(
        self: Gateway, request: Request, held: Reservation, number: int, seconds: float
    ) -> Attempt:
        allowed.append(seconds)
        return attempt(self, request, held, number, seconds)

    monkeypatch.setattr(Gateway, "attempt", spy)
    run(lambda tokens: 20.0, Clock())
    assert allowed[:3] == [250.0, 230.0, 210.0]


def test_a_wait_that_does_not_fit_ends_the_run_before_it() -> None:
    clock = Clock()
    result, made = run(lambda tokens: 100.0, clock)
    assert (result.stop, result.detail) == (Stop.BUDGET_EXHAUSTED, "wall_seconds")
    assert made == 2
    assert clock.now < Limits().wall_seconds


def test_a_run_ends_with_its_last_request() -> None:
    left = [2]

    def pace(tokens: int) -> float:
        if left[0] == 0:
            raise NoRequestsLeft
        left[0] -= 1
        return 0.0

    result, made = run(pace, Clock())
    assert (result.stop, result.detail, made) == (
        Stop.BUDGET_EXHAUSTED, "requests", 2,
    )  # fmt: skip
