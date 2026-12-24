"""Shared fixtures. Database tests use a real Postgres and are never skipped."""

from collections.abc import Iterator

import pytest
from api_database import create_api_database, migrate
from local_postgres import LocalPostgres, local_postgres
from pydantic import SecretStr
from shop_database import create_shop_database
from shop_testing import ShopTest

from nightshift_api.settings import Environment, Settings


@pytest.fixture(scope="session")
def postgres() -> Iterator[LocalPostgres]:
    with local_postgres() as server:
        yield server


@pytest.fixture(scope="session")
def database(postgres: LocalPostgres) -> str:
    """Return the name of a migrated database. Tests must not change its schema."""
    name = "nightshift"
    create_api_database(postgres, name)
    migrate(postgres, name, "upgrade", "head")
    return name


def api_settings_for(postgres: LocalPostgres, database: str) -> Settings:
    url = postgres.url("nightshift_api", database)
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(url),
        edge_hmac_key=SecretStr("ab" * 32),
    )


@pytest.fixture
def api_settings(postgres: LocalPostgres, database: str) -> Settings:
    return api_settings_for(postgres, database)


@pytest.fixture
def offline_settings() -> Settings:
    """Settings for a database that can't be reached."""
    url = "postgresql://offline-user:do-not-print-me@/offline-db?host=/offline-host"
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(url),
        edge_hmac_key=SecretStr("ab" * 32),
    )


@pytest.fixture
def shop() -> Iterator[ShopTest]:
    test = ShopTest()
    yield test
    test.close()


@pytest.fixture(scope="session")
def shop_database(postgres: LocalPostgres) -> str:
    """Return the name of a migrated and seeded database for the shop."""
    name = "shop"
    create_shop_database(postgres, name)
    return name
