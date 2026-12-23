"""The shop's database: roles, migrations, synthetic data and the pool."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from local_postgres import SUPERUSER, LocalPostgres
from pydantic import SecretStr
from shop_database import create_shop_database
from shop_testing import ShopTest, points

from nightshift_shop.database import Database
from nightshift_shop.errors import ServiceError
from nightshift_shop.migrate import MIGRATIONS, MigrationError, migrate
from nightshift_shop.runtime import Runtime
from nightshift_shop.seed import PRODUCT_COUNT, products, seed
from nightshift_shop.settings import DatabaseSettings

SCHEMAS = ("catalog", "checkout", "inventory")


def count(url: str, query: str) -> int:
    with psycopg.connect(url) as connection:
        row = connection.execute(query.encode()).fetchone()
    assert row is not None
    return int(row[0])


def test_each_role_can_use_only_its_own_schema(
    postgres: LocalPostgres, shop_database: str
) -> None:
    for role in SCHEMAS:
        with psycopg.connect(
            postgres.url(f"shop_{role}", shop_database), autocommit=True
        ) as connection:
            for schema in SCHEMAS:
                row = connection.execute(
                    "SELECT has_schema_privilege(%s, 'USAGE')", (schema,)
                ).fetchone()
                assert row == (role == schema,), (role, schema)
            for statement in (
                "CREATE TABLE public.extra (id int)",
                "CREATE SCHEMA extra",
                "TRUNCATE catalog.products",
                "SELECT * FROM public.shop_migrations",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(statement.encode())


def test_migrations_run_once_and_in_order(
    postgres: LocalPostgres, shop_database: str
) -> None:
    url = postgres.url("shop_owner", shop_database)
    assert migrate(url) == []
    with psycopg.connect(url) as connection:
        rows = connection.execute(
            "SELECT version FROM shop_migrations ORDER BY version"
        ).fetchall()
    files = sorted(path.stem for path in MIGRATIONS.glob("[0-9]*.sql"))
    assert [row[0] for row in rows] == files
    assert [name[:4] for name in files] == [
        f"{number:04}" for number in range(1, len(files) + 1)
    ]


@pytest.fixture
def empty_database(postgres: LocalPostgres) -> Iterator[str]:
    name = "shop_migration_test"
    create_shop_database(postgres, name, migrated=False)
    yield postgres.url("shop_owner", name)
    with psycopg.connect(
        postgres.url(SUPERUSER, "postgres"), autocommit=True
    ) as connection:
        connection.execute(f"DROP DATABASE {name}".encode())


def test_a_failed_migration_leaves_nothing_behind(
    empty_database: str, tmp_path: Path
) -> None:
    (tmp_path / "0001_good.sql").write_text("CREATE TABLE public.one (id int);")
    (tmp_path / "0002_bad.sql").write_text(
        "CREATE TABLE public.two (id int); SELECT broken;"
    )
    with pytest.raises(MigrationError, match="0002_bad"):
        migrate(empty_database, tmp_path)
    tables = "SELECT count(*) FROM pg_tables WHERE tablename IN ('one', 'two')"
    assert count(empty_database, tables) == 1
    (tmp_path / "0002_bad.sql").write_text("CREATE TABLE public.two (id int);")
    assert migrate(empty_database, tmp_path) == ["0002_bad"]
    # A migration that already ran must never change.
    (tmp_path / "0001_good.sql").write_text("CREATE TABLE public.other (id int);")
    with pytest.raises(MigrationError, match="0001_good"):
        migrate(empty_database, tmp_path)


def test_products_are_always_the_same_and_unique() -> None:
    first, second = products(), products()
    assert first == second
    assert len(first) == PRODUCT_COUNT == 2000
    assert len({product.product_id for product in first}) == PRODUCT_COUNT
    assert len({product.name for product in first}) == PRODUCT_COUNT
    assert all(product.price_minor > 0 and product.stock > 0 for product in first)


def test_seeding_again_changes_nothing(
    postgres: LocalPostgres, shop_database: str
) -> None:
    url = postgres.url("shop_owner", shop_database)
    assert seed(url) == 0
    assert count(url, "SELECT count(*) FROM catalog.products") == PRODUCT_COUNT
    assert count(url, "SELECT count(*) FROM inventory.stock") == PRODUCT_COUNT


def test_search_uses_an_index(postgres: LocalPostgres, shop_database: str) -> None:
    with psycopg.connect(postgres.url("shop_catalog", shop_database)) as connection:
        connection.execute("SET enable_seqscan = off")
        rows = connection.execute(
            "EXPLAIN SELECT product_id FROM catalog.products "
            "WHERE search @@ websearch_to_tsquery('simple', 'rice')"
        ).fetchall()
    assert "products_search_idx" in str(rows)


def database(shop: ShopTest, url: str, **settings: int | float) -> Database:
    values = DatabaseSettings.model_validate(
        {"database_url": SecretStr(url), **settings}
    )
    return Database(Runtime("catalog", values, shop.parts), values)


def test_the_pool_has_a_limit_and_reports_waiting(
    shop: ShopTest, postgres: LocalPostgres, shop_database: str
) -> None:
    async def run() -> None:
        url = postgres.url("shop_catalog", shop_database)
        store = database(shop, url, pool_size=2, pool_timeout_s=0.3)
        await store.open()
        release = asyncio.Event()

        async def hold() -> None:
            async with store.transaction():
                await release.wait()

        holders = [asyncio.create_task(hold()) for _ in range(2)]
        while store.pool.get_stats().get("pool_available", 0) or (
            store.pool.get_stats().get("pool_size", 0) < 2
        ):
            await asyncio.sleep(0.01)
        waiting = asyncio.create_task(store.check())
        await asyncio.sleep(0.1)
        used = {
            str(labels["state"]): value
            for labels, value in points(shop.reader, "db.client.connection.count")
        }
        assert used == {"used": 2, "idle": 0}
        [(_, pending)] = points(shop.reader, "db.client.connection.pending_requests")
        assert pending == 1
        with pytest.raises(ServiceError) as caught:
            await waiting
        assert caught.value.status == 503
        release.set()
        await asyncio.gather(*holders)
        await store.check()
        await store.close()

    asyncio.run(run())
    [line] = shop.events("database_failed")
    assert line["fields"] == {"error_type": "PoolTimeout"}


def test_a_slow_query_is_stopped(
    shop: ShopTest, postgres: LocalPostgres, shop_database: str
) -> None:
    async def run() -> None:
        url = postgres.url("shop_catalog", shop_database)
        store = database(shop, url, statement_timeout_ms=50)
        await store.open()
        try:
            with pytest.raises(ServiceError):
                async with store.transaction() as connection:
                    await connection.execute("SELECT pg_sleep(5)")
        finally:
            await store.close()

    asyncio.run(run())


def test_an_unreachable_database_is_reported_without_its_address(
    shop: ShopTest,
) -> None:
    async def run() -> None:
        url = "postgresql://user:hunter2@/db?host=/nowhere"
        store = database(shop, url, pool_timeout_s=0.2)
        await store.open()
        with pytest.raises(ServiceError):
            await store.check()
        await store.close()

    asyncio.run(run())
    assert "hunter2" not in shop.log.getvalue()
    assert "nowhere" not in shop.log.getvalue()
