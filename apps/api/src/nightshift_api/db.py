"""Async database access. Every query runs in a transaction with a time limit."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from nightshift_runs.database_url import parse_database_url

logger = logging.getLogger("nightshift_api")

CONNECT_TIMEOUT_S = 5
POOL_TIMEOUT_S = 5
POOL_SIZE = 2


class DatabaseUnavailableError(RuntimeError):
    """The database can't be used. The message never says why."""


def unavailable(error: Exception) -> DatabaseUnavailableError:
    # Only the type: the message can hold the host, user and query.
    logger.warning("database unavailable", extra={"error_type": type(error).__name__})
    return DatabaseUnavailableError("database unavailable")


class Database:
    def __init__(self, url: SecretStr) -> None:
        self.engine = create_async_engine(
            parse_database_url(url.get_secret_value()),
            pool_size=POOL_SIZE,
            max_overflow=0,
            pool_timeout=POOL_TIMEOUT_S,
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "connect_timeout": CONNECT_TIMEOUT_S,
                # Production uses a transaction pooler, which can give each
                # transaction another server connection. A prepared statement from
                # an earlier one would be missing there.
                "prepare_threshold": None,
            },
        )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.begin() as connection:
            # LOCAL ends with the transaction, so it can't leak through the pooler.
            await connection.execute(text("SET LOCAL statement_timeout = '2s'"))
            yield connection

    @asynccontextmanager
    async def work(self) -> AsyncIterator[AsyncConnection]:
        """A transaction that says only that the database can't be used, if so."""
        try:
            async with self.transaction() as connection:
                yield connection
        except (SQLAlchemyError, OSError) as error:
            raise unavailable(error) from None

    async def read_schema_revision(self) -> str:
        """Return the migration revision, which also proves the database works."""
        try:
            async with self.transaction() as connection:
                revision = await connection.scalar(
                    text("SELECT version_num FROM public.alembic_version")
                )
        except (SQLAlchemyError, OSError) as error:
            raise unavailable(error) from None
        if not isinstance(revision, str):
            raise DatabaseUnavailableError("database unavailable")
        return revision

    async def dispose(self) -> None:
        await self.engine.dispose()
