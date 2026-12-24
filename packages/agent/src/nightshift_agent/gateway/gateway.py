"""Make one call and write down everything about it (LLM-02).

It doesn't retry. A retry needs budget and has to be saved, so the loop decides.
"""

import hashlib
import time
from collections.abc import Callable

from nightshift_agent.budget import Reservation, Role
from nightshift_agent.gateway.adapter import Adapter, CallFailed
from nightshift_agent.gateway.messages import Effort, Reply, Request, Tokens
from nightshift_agent.gateway.prices import Price, Provider, UnknownModel, price_of
from nightshift_core.model import Sha256, StrictModel

ERROR = "error"


class CallRecord(StrictModel):
    """`cost_nano` is the reserved worst case if a failed call may have been charged.

    `tokens` is None for a failed call, because nobody reported any.
    """

    provider: Provider
    model: str
    answered_by: str | None
    effort: Effort
    max_output: int
    role: Role
    attempt: int
    tokens: Tokens | None
    latency_ms: int
    cost_nano: int
    outcome: str
    reason: str
    request_sha256: Sha256


class Attempt(StrictModel):
    record: CallRecord
    reply: Reply | None
    retry: bool = False
    maybe_charged: bool = False
    after: float | None = None


class Gateway:
    def __init__(
        self,
        adapter: Adapter,
        model: str,
        effort: Effort = Effort.MEDIUM,
        *,
        price: Price | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`price` is for the scripted model only. Others come from prices.toml.

        `clock` measures the latency. Tests that compare results stop it.
        """
        self.price = price or price_of(model)
        if self.price.provider is not adapter.provider:
            raise UnknownModel(
                f"there is no price for this model at {adapter.provider}"
            )
        self._adapter = adapter
        self._clock = clock
        self.model = model
        self.effort = effort

    @property
    def provider(self) -> Provider:
        return self._adapter.provider

    def attempt(
        self, request: Request, held: Reservation, number: int, seconds: float
    ) -> Attempt:
        started = self._clock()
        reply: Reply | None = None
        failed: CallFailed | None = None
        try:
            reply = self._adapter.send(request, seconds)
        except CallFailed as error:
            failed = error
        latency = int((self._clock() - started) * 1000)
        if reply is not None:
            cost = self.price.cost(reply.tokens)
        else:
            cost = held.cost_nano if failed and failed.maybe_charged else 0
        record = CallRecord(
            provider=self.provider,
            model=request.model,
            answered_by=reply.model if reply else None,
            effort=request.effort,
            max_output=request.max_output,
            role=held.role,
            attempt=number,
            tokens=reply.tokens if reply else None,
            latency_ms=latency,
            cost_nano=cost,
            outcome=reply.ending.value if reply else ERROR,
            reason=reply.reason if reply else str(failed),
            request_sha256=hashlib.sha256(
                request.model_dump_json().encode()
            ).hexdigest(),
        )
        return Attempt(
            record=record,
            reply=reply,
            retry=failed is not None and failed.retry,
            maybe_charged=failed is not None and failed.maybe_charged,
            after=failed.after if failed else None,
        )
