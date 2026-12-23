"""A Redis client with a time limit. Commands are never repeated automatically."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from nightshift_shop.errors import unavailable
from nightshift_shop.settings import RedisSettings

if TYPE_CHECKING:
    from nightshift_shop.runtime import Runtime


class RedisStore:
    def __init__(
        self, runtime: Runtime, settings: RedisSettings, *, required: bool = True
    ) -> None:
        self.runtime = runtime
        if runtime.parts.redis is not None:
            self.client = runtime.parts.redis()
        else:
            self.client = Redis.from_url(
                settings.redis_url.get_secret_value(),
                decode_responses=True,
                socket_timeout=settings.redis_timeout_s,
                socket_connect_timeout=settings.redis_timeout_s,
                # By default it would repeat any command, also one that isn't safe.
                retry=Retry(NoBackoff(), 0),
            )
        runtime.telemetry.instrument_redis(self.client)
        runtime.on_stop.append(self.client.aclose)
        if required:
            runtime.checks["redis"] = self.check

    async def check(self) -> None:
        await self.client.ping()

    @contextmanager
    def errors_hidden(self) -> Iterator[None]:
        """Turn any Redis failure into an answer without details."""
        try:
            yield
        except (RedisError, OSError, TimeoutError) as error:
            self.failed(error)
            raise unavailable() from None

    def failed(self, error: Exception) -> None:
        self.runtime.log.error(
            "redis_failed",
            "Redis could not be used.",
            error_type=type(error).__name__,
        )


def message(payload: BaseModel, headers: dict[str, str]) -> dict[Any, Any]:
    """Build a stream message. The headers carry the trace of the sender."""
    return {"payload": payload.model_dump_json(), **headers}
