"""The cart service, with an in-memory Redis."""

from collections.abc import Iterator

import pytest
from shop_testing import ServiceClient, ShopTest

from nightshift_shop.services.cart import CartSettings, create_app

CART = "/carts/7d444840-9dc0-41d1-b245-5ffdce74fad2"


@pytest.fixture
def client(shop: ShopTest) -> Iterator[ServiceClient]:
    settings = CartSettings.model_validate({"redis_url": "redis://unused"})
    with ServiceClient(create_app(settings, shop.parts)) as client:
        yield client


def put(client: ServiceClient, product: str, quantity: object) -> int:
    body = {"quantity": quantity}
    return client.request("PUT", f"{CART}/items/{product}", json=body).status_code


def items(client: ServiceClient) -> dict[str, int]:
    body = client.get(CART).json()
    return {item["product_id"]: item["quantity"] for item in body["items"]}


def test_add_read_remove_and_clear(client: ServiceClient) -> None:
    assert items(client) == {}
    assert put(client, "P00002", 2) == 200
    assert put(client, "P00001", 1) == 200
    assert put(client, "P00002", 5) == 200  # The quantity is set, not added.
    assert items(client) == {"P00001": 1, "P00002": 5}
    assert client.request("DELETE", f"{CART}/items/P00001").status_code == 200
    assert items(client) == {"P00002": 5}
    assert client.request("DELETE", CART).status_code == 204
    assert items(client) == {}


@pytest.mark.parametrize("quantity", [0, -1, 21, "2", 1.5, None, True])
def test_quantities_are_limited(client: ServiceClient, quantity: object) -> None:
    assert put(client, "P00001", quantity) == 422


def test_ids_have_a_fixed_form(client: ServiceClient) -> None:
    assert client.get("/carts/my-cart").status_code == 422
    assert put(client, "anything", 1) == 422


def test_a_cart_holds_a_limited_number_of_products(client: ServiceClient) -> None:
    for number in range(1, 51):
        assert put(client, f"P{number:05}", 1) == 200
    assert put(client, "P00051", 1) == 409
    assert put(client, "P00050", 2) == 200
    assert len(items(client)) == 50


def test_carts_expire(client: ServiceClient, shop: ShopTest) -> None:
    put(client, "P00001", 1)

    async def times() -> list[int]:
        redis = shop.redis()
        return [await redis.ttl(key) for key in await redis.keys("*")]

    assert client.run(times()) == [86_400]


def test_a_missing_redis_is_an_error_without_details(shop: ShopTest) -> None:
    shop.redis_server.connected = False
    settings = CartSettings.model_validate({"redis_url": "redis://:hunter2@unused"})
    with ServiceClient(create_app(settings, shop.parts)) as client:
        response = client.get(CART)
        assert (response.status_code, response.json()["code"]) == (503, "unavailable")
        assert client.get("/ready").status_code == 503
        assert client.get("/live").status_code == 200
    assert shop.events("redis_failed")
    assert "hunter2" not in shop.log.getvalue()
