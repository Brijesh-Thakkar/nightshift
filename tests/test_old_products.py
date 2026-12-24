"""The long history of the catalog must cost time, and never change an answer."""

import psycopg
from fakeredis import FakeRedis
from local_postgres import SUPERUSER, LocalPostgres
from shop_database import create_shop_database
from shop_testing import ServiceClient, ShopTest

from nightshift_shop.services.catalog import CatalogSettings, create_app
from stage import OLD_COPIES, OLD_PRODUCTS

SEARCHES = ("bananas", "premium rice puffs", "classic face wash", "personal care")


def test_customers_never_find_an_old_product(
    postgres: LocalPostgres, shop: ShopTest
) -> None:
    create_shop_database(postgres, "shop_with_history")
    settings = CatalogSettings.model_validate(
        {
            "database_url": postgres.url("shop_catalog", "shop_with_history"),
            "redis_url": "redis://unused",
        }
    )

    def answers() -> list[object]:
        with ServiceClient(create_app(settings, shop.parts)) as client:
            found = [client.get(f"/products?q={text}&limit=50") for text in SEARCHES]
        assert [answer.status_code for answer in found] == [200] * len(SEARCHES)
        return [answer.json() for answer in found]

    before = answers()
    FakeRedis(server=shop.redis_server).flushall()  # Or the cache would answer.
    few = OLD_PRODUCTS.replace(f"1, {OLD_COPIES}", "1, 3")
    with psycopg.connect(postgres.url(SUPERUSER, "shop_with_history")) as connection:
        assert connection.execute(few).rowcount == 6000
        # The search column is about as large as that of a real product.
        [size] = connection.execute(
            "SELECT avg(pg_column_size(search)) FILTER (WHERE product_id LIKE 'Z%')"
            " / avg(pg_column_size(search)) FILTER (WHERE product_id LIKE 'P%')"
            " FROM catalog.products"
        ).fetchone() or [0]
    assert 0.7 < float(size) < 1.5
    assert answers() == before
