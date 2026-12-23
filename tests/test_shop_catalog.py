"""The catalog service, with a real Postgres and an in-memory Redis."""

from collections.abc import Callable, Iterator

import pytest
from fakeredis import FakeAsyncRedis
from local_postgres import LocalPostgres
from shop_testing import ServiceClient, ShopTest, points

from nightshift_shop.services.catalog import CatalogSettings, create_app


@pytest.fixture
def settings(postgres: LocalPostgres, shop_database: str) -> CatalogSettings:
    return CatalogSettings.model_validate(
        {
            "database_url": postgres.url("shop_catalog", shop_database),
            "redis_url": "redis://unused",
        }
    )


@pytest.fixture
def client(shop: ShopTest, settings: CatalogSettings) -> Iterator[ServiceClient]:
    with ServiceClient(create_app(settings, shop.parts)) as client:
        yield client


def results(shop: ShopTest) -> dict[tuple[object, object], float]:
    found = points(shop.reader, "cache.requests")
    return {(labels["cache"], labels["result"]): value for labels, value in found}


def test_returns_one_product(client: ServiceClient) -> None:
    body = client.get("/products/P00001").json()
    assert body["product_id"] == "P00001"
    assert set(body) == {
        "product_id", "name", "category", "description", "price_minor", "currency"
    }  # fmt: skip


@pytest.mark.parametrize(("path", "status"), [("P99999", 404), ("robots.txt", 422)])
def test_an_unknown_product_is_an_error(
    client: ServiceClient, path: str, status: int
) -> None:
    assert client.get(f"/products/{path}").status_code == status


def test_search_finds_words_and_pages(client: ServiceClient) -> None:
    query = {"q": "premium rice", "limit": 3}
    first = client.get("/products", params=query).json()
    assert len(first["items"]) == 3
    assert all("Rice" in item["name"] for item in first["items"])
    second = client.get("/products", params={**query, "offset": 3}).json()
    ids = [item["product_id"] for page in (first, second) for item in page["items"]]
    assert len(set(ids)) == len(ids) > 3
    assert client.get("/products", params={"q": "zzz"}).json()["items"] == []
    assert len(client.get("/products").json()["items"]) == 20


@pytest.mark.parametrize("text", ["'", '"', "a & | !", "%", "-", "\\", ":*", "😀"])
def test_search_accepts_any_text(client: ServiceClient, text: str) -> None:
    assert client.get("/products", params={"q": text}).status_code == 200


@pytest.mark.parametrize(
    "query",
    [{"q": "x" * 101}, {"q": ""}, {"q": "a\0b"}, {"limit": 51}, {"offset": 1001}],
)
def test_search_input_is_limited(
    client: ServiceClient, query: dict[str, str | int]
) -> None:
    assert client.get("/products", params=query).status_code == 422


def test_the_search_text_is_logged_as_a_field(
    client: ServiceClient, shop: ShopTest
) -> None:
    client.get("/products", params={"q": "rice"})
    [line] = shop.events("search_performed")
    assert line["message"] == "Search performed."
    assert line["fields"]["search_text"] == "rice"


def test_the_second_read_comes_from_the_cache(
    client: ServiceClient, shop: ShopTest
) -> None:
    for path in ("/products/P00002", "/products?q=rice"):
        assert client.get(path).json() == client.get(path).json()
    assert results(shop) == {
        ("product", "miss"): 1,
        ("product", "hit"): 1,
        ("search", "miss"): 1,
        ("search", "hit"): 1,
    }


def test_cache_times_differ_so_entries_do_not_expire_together(
    client: ServiceClient, shop: ShopTest
) -> None:
    for number in range(1, 31):
        client.get(f"/products/P{number:05}")

    async def times() -> list[int]:
        redis = shop.redis()
        return [await redis.ttl(key) for key in await redis.keys("*")]

    found = client.run(times())
    assert len(found) == 30
    assert all(48 <= seconds <= 72 for seconds in found)
    assert len(set(found)) > 3


def broken_redis(shop: ShopTest) -> Callable[[], FakeAsyncRedis]:
    shop.redis_server.connected = False
    return shop.redis


def test_works_without_its_cache(shop: ShopTest, settings: CatalogSettings) -> None:
    shop.parts.redis = broken_redis(shop)
    with ServiceClient(create_app(settings, shop.parts)) as client:
        assert client.get("/products/P00001").status_code == 200
        assert client.get("/ready").status_code == 200
    assert results(shop) == {("product", "error"): 1}


def test_a_damaged_cache_entry_is_replaced(
    client: ServiceClient, shop: ShopTest
) -> None:
    expected = client.get("/products/P00003").json()

    async def damage() -> None:
        redis = shop.redis()
        for key in await redis.keys("*"):
            await redis.set(key, "{")

    client.run(damage())
    assert client.get("/products/P00003").json() == expected


def test_is_not_ready_without_its_database(shop: ShopTest) -> None:
    settings = CatalogSettings.model_validate(
        {
            "database_url": "postgresql://user:hunter2@/db?host=/nowhere",
            "redis_url": "redis://unused",
            "pool_timeout_s": 0.1,
        }
    )
    with ServiceClient(create_app(settings, shop.parts)) as client:
        assert client.get("/live").status_code == 200
        assert client.get("/ready").status_code == 503
        response = client.get("/products/P00001")
        assert (response.status_code, response.json()["code"]) == (503, "unavailable")
    assert "hunter2" not in shop.log.getvalue()
