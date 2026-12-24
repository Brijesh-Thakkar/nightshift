"""Short transactions on Postgres, tried again if the connection fails."""

import time
from collections.abc import Callable

import psycopg
from pydantic import SecretStr

from nightshift_runs.database_url import parse_database_url

type Connection = psycopg.Connection[tuple[object, ...]]

CONNECT_TIMEOUT_S = 3
TRIES = 4
WAITS_S = (0.5, 1.0, 2.0)


class DatabaseDown(Exception):
    """The database can't be used now. The message never says why."""


class Database:
    """One connection, used by one thread.

    `run` may do its work twice: if a connection breaks during a commit, nobody knows
    whether it counted. So the work has to notice when it was already done.
    """

    def __init__(
        self, url: SecretStr, *, timeout_ms: int = 5000, tries: int = TRIES
    ) -> None:
        self._url = parse_database_url(url.get_secret_value()).set(
            drivername="postgresql"
        )
        self._timeout_ms = timeout_ms
        self._tries = tries
        self._connection: Connection | None = None

    def run[T](self, work: Callable[[Connection], T]) -> T:
        for attempt in range(self._tries):
            if attempt:
                time.sleep(WAITS_S[attempt - 1])
            try:
                connection = self._connect()
                with connection.transaction():
                    # LOCAL ends with the transaction, so a pooler can't leak it.
                    connection.execute(
                        "SELECT set_config('statement_timeout', %s, true)",
                        (str(self._timeout_ms),),
                    )
                    return work(connection)
            except psycopg.OperationalError:
                self.close()
        raise DatabaseDown("the database can't be used")

    def _connect(self) -> Connection:
        if self._connection is None:
            self._connection = psycopg.connect(
                self._url.render_as_string(hide_password=False),
                autocommit=True,
                connect_timeout=CONNECT_TIMEOUT_S,
                # Production uses a transaction pooler, which can't keep these.
                prepare_threshold=None,
            )
        return self._connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
