"""A Postgres pool with a set size. Every query runs in a transaction."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from nightshift_shop.errors import unavailable
from nightshift_shop.settings import DatabaseSettings

if TYPE_CHECKING:
    from nightshift_shop.runtime import Runtime

CONNECT_TIMEOUT_S = 3


class Database:
    def __init__(self, runtime: Runtime, settings: DatabaseSettings) -> None:
        self.runtime = runtime
        self.size = settings.pool_size

        async def configure(connection: AsyncConnection[DictRow]) -> None:
            runtime.telemetry.instrument_connection(connection)

        limit = settings.statement_timeout_ms
        self.pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            settings.database_url.get_secret_value(),
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": CONNECT_TIMEOUT_S,
                "application_name": runtime.name,
                "options": f"-c statement_timeout={limit} -c lock_timeout={limit}",
            },
            min_size=1,
            max_size=settings.pool_size,
            timeout=settings.pool_timeout_s,
            configure=configure,
            open=False,
        )
        runtime.on_start.append(self.open)
        runtime.on_stop.append(self.close)
        runtime.checks["database"] = self.check
        self._report(runtime)

    def _report(self, runtime: Runtime) -> None:
        def stat(name: str) -> int:
            return self.pool.get_stats().get(name, 0)

        gauge = runtime.metrics.gauge
        gauge(
            "db.client.connection.count",
            "{connection}",
            "Open connections by state.",
            lambda: [
                (stat("pool_size") - stat("pool_available"), {"state": "used"}),
                (stat("pool_available"), {"state": "idle"}),
            ],
        )
        gauge(
            "db.client.connection.max",
            "{connection}",
            "The size limit of the pool.",
            lambda: [(self.size, {})],
        )
        gauge(
            "db.client.connection.pending_requests",
            "{request}",
            "Requests that wait for a connection now.",
            lambda: [(stat("requests_waiting"), {})],
        )
        gauge(
            "db.client.connection.wait_time.total",
            "ms",
            "Time spent waiting for a connection since the start.",
            lambda: [(stat("requests_wait_ms"), {})],
        )

    async def open(self) -> None:
        # The service starts even if the database is down. /ready then says so.
        await self.pool.open(wait=False)

    async def close(self) -> None:
        await self.pool.close(timeout=2)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        """Commit at the end, or roll back if anything fails."""
        try:
            async with self.pool.connection() as connection:
                yield connection
        except (PoolTimeout, PoolClosed, psycopg.OperationalError) as error:
            # Only the class: the message can hold the address and the query.
            self.runtime.log.error(
                "database_failed",
                "The database could not be used.",
                error_type=type(error).__name__,
            )
            raise unavailable() from None

    async def check(self) -> None:
        async with self.transaction() as connection:
            await connection.execute("SELECT 1")
