"""Shared fixtures. Database tests use a real Postgres and are never skipped."""

from collections.abc import Iterator

import pytest
from local_postgres import LocalPostgres, local_postgres


@pytest.fixture(scope="session")
def postgres() -> Iterator[LocalPostgres]:
    with local_postgres() as server:
        yield server
