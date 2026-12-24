"""Space out requests, so that a provider's limits per minute are never reached.

Google's free tier counts requests and input tokens of the whole project in a minute.
A run that ignored this would cause its own HTTP 429 errors.

Waiting counts as working time. The five minutes of PRD section 6.3 are a promise to the
visitor and to the platform, so a wait must not make them longer. A wait that doesn't
fit in what is left ends the run as `wall_seconds`.
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# A second more than a minute, because our clock and the provider's differ a little.
WINDOW_S = 61.0


class NoRequestsLeft(Exception):
    """The run has made every request that was set aside for it."""


# Takes the input tokens of the next request, books its turn, and returns the seconds to
# wait for it. It can raise NoRequestsLeft.
type Pace = Callable[[int], float]


def no_wait(input_tokens: int) -> float:
    """For the scripted model, and for a provider without such limits."""
    return 0.0


@dataclass(frozen=True)
class Booked:
    """A request that was made, or that has its turn soon."""

    at: float
    input_tokens: int


def next_turn(
    booked: Sequence[Booked],
    now: float,
    input_tokens: int,
    *,
    requests: int,
    tokens: int,
) -> float:
    """Return the first moment at which one more request keeps both limits.

    Turns are handed out in order, so nobody can be overtaken for ever. A request that
    is larger than the limit alone gets a minute of its own.
    """
    times = sorted(booked, key=lambda item: item.at)
    turn = max(now, times[-1].at if times else now)
    recent = [item for item in times if item.at > turn - WINDOW_S]
    while recent and (
        len(recent) >= requests
        or sum(item.input_tokens for item in recent) + input_tokens > tokens
    ):
        turn = max(turn, recent.pop(0).at + WINDOW_S)
        recent = [item for item in recent if item.at > turn - WINDOW_S]
    return turn


class LocalPace:
    """The limits for one process, such as an evaluation."""

    def __init__(
        self,
        requests: int,
        tokens: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._requests = requests
        self._tokens = tokens
        self._clock = clock
        self._booked: list[Booked] = []

    def __call__(self, input_tokens: int) -> float:
        now = self._clock()
        self._booked = [item for item in self._booked if item.at > now - WINDOW_S]
        turn = next_turn(
            self._booked,
            now,
            input_tokens,
            requests=self._requests,
            tokens=self._tokens,
        )
        self._booked.append(Booked(turn, input_tokens))
        return turn - now

    def rest(self) -> float:
        """Return the seconds until no earlier request counts any more."""
        last = max((item.at for item in self._booked), default=None)
        return 0.0 if last is None else max(0.0, last + WINDOW_S - self._clock())
