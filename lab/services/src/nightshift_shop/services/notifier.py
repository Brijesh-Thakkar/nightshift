"""Tells customers about their orders, one event at a time and in order.

An event that fails is tried again, with growing waits, until it works or someone takes
it away. The events behind it wait. Run only one notifier: a second one would handle
events at the same time, and so out of order.
"""

import asyncio
import time
from typing import Any

from fastapi import APIRouter, FastAPI
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Link, SpanKind
from pydantic import Field
from redis.exceptions import RedisError, ResponseError

from nightshift_shop.errors import ServiceError
from nightshift_shop.redis_store import RedisStore
from nightshift_shop.retry import backoff
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import OrderPlaced
from nightshift_shop.settings import RedisSettings

STREAM = "orders.events"
GROUP = "notifier"
# A fixed name, so that after a restart it gets back the event it was working on.
CONSUMER = "notifier"
NOTIFICATION_TTL_S = 604_800


class NotifierSettings(RedisSettings):
    # Longer than block_ms, because Redis answers only after that wait.
    redis_timeout_s: float = Field(default=5.0, gt=0, le=30)
    block_ms: int = Field(default=2_000, ge=1, le=4_000)
    retry_base_s: float = Field(default=0.5, gt=0, le=60)
    retry_cap_s: float = Field(default=30.0, gt=0, le=600)
    lag_interval_s: float = Field(default=5.0, gt=0, le=60)


class Notifier:
    def __init__(self, runtime: Runtime, settings: NotifierSettings) -> None:
        self.runtime = runtime
        self.settings = settings
        self.store = RedisStore(runtime, settings)
        self.lag: int | None = None
        self.failing: str | None = None
        self.attempt = 0
        runtime.metrics.gauge(
            "messaging.consumer.lag",
            "{message}",
            "Events that are not handled yet.",
            lambda: [] if self.lag is None else [(self.lag, {"stream": STREAM})],
        )

    async def run(self) -> None:
        outages = 0
        while True:
            try:
                await self.create_group()
                while True:
                    await self.step()
                    outages = 0
            except (RedisError, OSError, TimeoutError, ServiceError) as error:
                self.store.failed(error)
                outages += 1
                await asyncio.sleep(self.wait(outages))

    async def create_group(self) -> None:
        try:
            with self.runtime.telemetry.quiet():
                await self.store.client.xgroup_create(
                    STREAM, GROUP, id="0", mkstream=True
                )
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    async def step(self) -> None:
        """Handle one event. One that already failed always comes first."""
        found = await self.read("0") or await self.read(">")
        if found is None:
            return
        message_id, fields = found
        if message_id != self.failing:
            self.failing, self.attempt = message_id, 0
        self.attempt += 1
        if not fields:
            self.runtime.log.warning(
                "event_missing",
                "An event was removed before it was handled.",
                message_id=message_id,
            )
        elif not await self.handled(message_id, fields):
            return
        with self.runtime.telemetry.quiet():
            await self.store.client.xack(STREAM, GROUP, message_id)
        self.failing = None

    async def read(self, start: str) -> tuple[str, dict[str, str]] | None:
        """Read one event: `0` means one of ours that is unfinished, `>` a new one."""
        with self.runtime.telemetry.quiet():
            answer: Any = await self.store.client.xreadgroup(
                GROUP,
                CONSUMER,
                {STREAM: start},
                count=1,
                block=self.settings.block_ms if start == ">" else None,
            )
        for _, entries in answer or []:
            for message_id, fields in entries:
                return str(message_id), dict(fields or {})
        return None

    async def handled(self, message_id: str, fields: dict[str, str]) -> bool:
        telemetry = self.runtime.telemetry
        sender = trace.get_current_span(telemetry.context_from(fields))
        context = sender.get_span_context()
        try:
            # Its own trace, linked to the order's. An event can wait for a long time.
            with telemetry.tracer.start_as_current_span(
                f"process {STREAM}",
                context=Context(),
                kind=SpanKind.CONSUMER,
                links=[Link(context)] if context.is_valid else [],
            ):
                await self.notify(fields)
        except RedisError, OSError, TimeoutError:
            raise  # Redis is down. That isn't the event's doing.
        except Exception as error:
            wait = self.wait(self.attempt)
            self.runtime.metrics.events.add(1, {"result": "error"})
            self.runtime.log.error(
                "event_failed",
                "An event could not be handled and will be tried again.",
                message_id=message_id,
                attempt=self.attempt,
                error_type=type(error).__name__,
                retry_in_ms=round(wait * 1000),
            )
            await asyncio.sleep(wait)
            return False
        self.runtime.metrics.events.add(1, {"result": "ok"})
        # Redis starts the ID of a message with the time in milliseconds.
        sent = int(message_id.partition("-")[0]) / 1000
        self.runtime.metrics.delivery.record(max(0.0, time.time() - sent))
        return True

    async def notify(self, fields: dict[str, str]) -> None:
        event = OrderPlaced.model_validate_json(fields["payload"])
        # The same event can arrive twice, but the customer is told once.
        created = await self.store.client.set(
            f"notification:{event.order_id}",
            event.model_dump_json(),
            nx=True,
            ex=NOTIFICATION_TTL_S,
        )
        if created:
            self.runtime.log.info(
                "notification_sent", "Notification sent.", order_id=event.order_id
            )

    def wait(self, attempt: int) -> float:
        return backoff(attempt, self.settings.retry_base_s, self.settings.retry_cap_s)

    async def measure_lag(self) -> None:
        """Runs beside the consumer, so a stuck event shows as growing lag."""
        while True:
            try:
                with self.runtime.telemetry.quiet():
                    groups = await self.store.client.xinfo_groups(STREAM)
                for group in groups:
                    if group["name"] == GROUP:
                        self.lag = group["pending"] + (group["lag"] or 0)
            except RedisError, OSError, TimeoutError:
                self.lag = None  # Unknown. The consumer reports the outage.
            await asyncio.sleep(self.settings.lag_interval_s)


def create_app(settings: NotifierSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("notifier", settings, parts)
    notifier = Notifier(runtime, settings)
    runtime.background(notifier.run)
    runtime.background(notifier.measure_lag)
    return runtime.app(APIRouter())
