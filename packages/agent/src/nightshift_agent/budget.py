"""Every limit of PRD section 6.3, checked before anything is spent.

The worst case of a call is reserved first: the whole prompt at the dearest price for
input, and the longest answer that the provider is told to allow. What wasn't used is
given back afterwards. AIOpsLab (https://arxiv.org/abs/2501.06706) found that extra
steps stop helping past a point, so the number of steps is limited too.

One run has one budget and uses it from one thread.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import Field

from nightshift_agent.gateway.messages import Tokens
from nightshift_agent.gateway.prices import Price
from nightshift_core.model import StrictModel

LONGEST_ANSWER = 4_000  # Output tokens of one call, thinking included.
SHORTEST_ANSWER = 1_000  # With less room than this, a call isn't worth making.
NEAR_PERCENT = 80


class Limit(StrEnum):
    TURNS = "turns"
    TOOL_CALLS = "tool_calls"
    INPUT_TOKENS = "input_tokens"
    PROMPT_TOKENS = "prompt_tokens"
    OUTPUT_TOKENS = "output_tokens"
    WALL_SECONDS = "wall_seconds"
    REQUESTS = "requests"  # Set aside for the run by whoever started it.
    COST = "cost"


class BudgetExhausted(Exception):
    """A limit would be passed, so the run ends."""

    def __init__(self, limit: Limit) -> None:
        super().__init__(f"the limit for {limit.value} is reached")
        self.limit = limit


type Amount = Annotated[int, Field(ge=0)]


class Limits(StrictModel):
    turns: Amount = 18
    reader_turns: Amount = 1
    spare_turns: Amount = 1  # Used if the second reader's answer is unusable.
    tool_calls: Amount = 40
    input_tokens: Amount = 500_000
    prompt_tokens: Amount = 90_000
    output_tokens: Amount = 15_000
    wall_seconds: Amount = 300
    cost_nano: Amount = 100_000_000


class Role(StrEnum):
    """What a call is for. Each role has its own turns."""

    INVESTIGATE = "investigate"
    SECOND_READ = "second_read"


class Keep(StrictModel):
    """What must be left over for a later call."""

    input_tokens: Amount
    output_tokens: Amount
    seconds: Amount


NOTHING = Keep(input_tokens=0, output_tokens=0, seconds=0)


class Reservation(StrictModel):
    """`output_tokens` is also the longest answer to allow in the request."""

    role: Role
    input_tokens: Amount
    output_tokens: Amount
    cost_nano: Amount


class Budget:
    def __init__(self, limits: Limits, price: Price) -> None:
        self.limits = limits
        self.price = price
        self.input_tokens = 0
        self.output_tokens = 0
        self.committed_cost_nano = 0  # Spent, plus what is reserved right now.
        self.tool_calls = 0
        self.elapsed = 0.0
        self._largest_prompt = 0
        self._turns = dict.fromkeys(Role, 0)

    @property
    def turns(self) -> int:
        return sum(self._turns.values())

    def advance(self, elapsed: float) -> None:
        """Set how many seconds the run has been working."""
        self.elapsed = max(self.elapsed, elapsed)

    def seconds_left(self, keep: Keep = NOTHING) -> float:
        return max(0.0, self.limits.wall_seconds - keep.seconds - self.elapsed)

    def reserve_call(
        self, role: Role, prompt_tokens: int, keep: Keep = NOTHING
    ) -> Reservation:
        """Set aside the worst case of one call, or raise if it doesn't fit."""
        limits = self.limits
        if self.seconds_left(keep) <= 0:
            raise BudgetExhausted(Limit.WALL_SECONDS)
        if self._turns[role] >= self._turns_for(role):
            raise BudgetExhausted(Limit.TURNS)
        if prompt_tokens > min(limits.prompt_tokens, self.price.prompt_limit):
            raise BudgetExhausted(Limit.PROMPT_TOKENS)
        if self.input_tokens + prompt_tokens + keep.input_tokens > limits.input_tokens:
            raise BudgetExhausted(Limit.INPUT_TOKENS)
        room = limits.output_tokens - self.output_tokens - keep.output_tokens
        if room < SHORTEST_ANSWER:
            raise BudgetExhausted(Limit.OUTPUT_TOKENS)
        kept = self.price.worst_case(keep.input_tokens, keep.output_tokens)
        money = limits.cost_nano - self.committed_cost_nano - kept
        money -= self.price.worst_case(prompt_tokens, 0)
        if money < self.price.worst_case(0, SHORTEST_ANSWER):
            raise BudgetExhausted(Limit.COST)
        affordable = money // max(1, self.price.output_nano)
        output = min(LONGEST_ANSWER, room, affordable)
        reservation = Reservation(
            role=role,
            input_tokens=prompt_tokens,
            output_tokens=output,
            cost_nano=self.price.worst_case(prompt_tokens, output),
        )
        self._turns[role] += 1
        self.input_tokens += prompt_tokens
        self.output_tokens += output
        self.committed_cost_nano += reservation.cost_nano
        return reservation

    def settle(self, reservation: Reservation, tokens: Tokens) -> None:
        """Replace a reservation by what was really used."""
        self._give_back(reservation)
        self._turns[reservation.role] += 1
        self.input_tokens += tokens.prompt
        self.output_tokens += tokens.output
        self.committed_cost_nano += self.price.cost(tokens)
        self._largest_prompt = max(self._largest_prompt, tokens.prompt)
        # Only a provider that reports more than it was allowed can get here.
        for limit, spent, most in (
            (Limit.INPUT_TOKENS, self.input_tokens, self.limits.input_tokens),
            (Limit.OUTPUT_TOKENS, self.output_tokens, self.limits.output_tokens),
            (Limit.COST, self.committed_cost_nano, self.limits.cost_nano),
        ):
            if spent > most:
                raise BudgetExhausted(limit)

    def release(self, reservation: Reservation) -> None:
        """The provider refused the call with an error, so it charged nothing."""
        self._give_back(reservation)

    def forfeit(self, reservation: Reservation) -> None:
        """Nobody knows if the call was charged, so count all of it."""
        self._turns[reservation.role] -= 1

    def reserve_tools(self, count: int) -> None:
        """All tool calls of one turn fit, or none is run."""
        if self.tool_calls + count > self.limits.tool_calls:
            raise BudgetExhausted(Limit.TOOL_CALLS)
        self.tool_calls += count

    def near(self) -> tuple[Limit, ...]:
        """Return each limit of which at least 80% is used."""
        limits = self.limits
        used = {
            Limit.TURNS: (self._turns[Role.INVESTIGATE], limits.turns),
            Limit.TOOL_CALLS: (self.tool_calls, limits.tool_calls),
            Limit.INPUT_TOKENS: (self.input_tokens, limits.input_tokens),
            Limit.PROMPT_TOKENS: (self._largest_prompt, limits.prompt_tokens),
            Limit.OUTPUT_TOKENS: (self.output_tokens, limits.output_tokens),
            Limit.WALL_SECONDS: (self.elapsed, limits.wall_seconds),
            Limit.COST: (self.committed_cost_nano, limits.cost_nano),
        }
        return tuple(
            limit
            for limit, (spent, most) in used.items()
            if 100 * spent >= NEAR_PERCENT * most
        )

    def _turns_for(self, role: Role) -> int:
        if role is Role.INVESTIGATE:
            return self.limits.turns
        return self.limits.reader_turns + self.limits.spare_turns

    def _give_back(self, reservation: Reservation) -> None:
        self._turns[reservation.role] -= 1
        self.input_tokens -= reservation.input_tokens
        self.output_tokens -= reservation.output_tokens
        self.committed_cost_nano -= reservation.cost_nano
