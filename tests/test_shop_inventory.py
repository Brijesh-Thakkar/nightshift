"""The inventory service, with a real Postgres."""

import asyncio
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from local_postgres import LocalPostgres
from shop_testing import ServiceClient, ShopTest

from nightshift_shop.services.inventory import InventorySettings, create_app


class Stock:
    """Set and read stock directly, as the shop's owner."""

    def __init__(self, url: str) -> None:
        self.url = url

    def set(self, **levels: int) -> None:
        with psycopg.connect(self.url) as connection:
            for product, available in levels.items():
                connection.execute(
                    "UPDATE inventory.stock SET available = %s, reserved = 0"
                    " WHERE product_id = %s",
                    (available, product),
                )

    def read(self, product: str) -> tuple[int, int]:
        with psycopg.connect(self.url) as connection:
            row = connection.execute(
                "SELECT available, reserved FROM inventory.stock WHERE product_id = %s",
                (product,),
            ).fetchone()
        assert row is not None
        return row[0], row[1]


@pytest.fixture
def stock(postgres: LocalPostgres, shop_database: str) -> Stock:
    levels = Stock(postgres.url("shop_owner", shop_database))
    levels.set(P00001=10, P00002=10, P00003=1)
    return levels


def settings(postgres: LocalPostgres, name: str, **more: float) -> InventorySettings:
    url = postgres.url("shop_inventory", name)
    return InventorySettings.model_validate({"database_url": url, **more})


@pytest.fixture
def client(
    shop: ShopTest, postgres: LocalPostgres, shop_database: str, stock: Stock
) -> Iterator[ServiceClient]:
    app = create_app(settings(postgres, shop_database), shop.parts)
    with ServiceClient(app) as client:
        yield client


def body(**quantities: int) -> dict[str, Any]:
    return {
        "items": [
            {"product_id": name, "quantity": count}
            for name, count in quantities.items()
        ]
    }


def new_path() -> str:
    return f"/reservations/{uuid4()}"


def test_reserve_and_confirm(client: ServiceClient, stock: Stock) -> None:
    path = new_path()
    response = client.request("PUT", path, json=body(P00001=3, P00002=1))
    assert response.status_code == 200
    answer = response.json()
    assert answer["state"] == "held"
    total = sum(line["price_minor"] * line["quantity"] for line in answer["lines"])
    assert answer["total_minor"] == total > 0
    assert stock.read("P00001") == (7, 3)
    for _ in range(2):  # Repeating it changes nothing.
        confirmed = client.request("PUT", f"{path}/confirmation")
        assert (confirmed.status_code, confirmed.json()["state"]) == (200, "confirmed")
        assert stock.read("P00001") == (7, 0)


def test_the_same_reservation_is_made_once(client: ServiceClient, stock: Stock) -> None:
    path = new_path()
    request = ("PUT", path, body(P00001=2))
    for response in client.together(request, request, request):
        assert response.status_code == 200
    assert stock.read("P00001") == (8, 2)


@pytest.mark.parametrize("confirm", [False, True])
def test_release_puts_the_stock_back_once(
    client: ServiceClient, stock: Stock, confirm: bool
) -> None:
    path = new_path()
    client.request("PUT", path, json=body(P00001=4))
    if confirm:
        client.request("PUT", f"{path}/confirmation")
    for _ in range(2):
        assert client.request("DELETE", path).status_code == 204
        assert stock.read("P00001") == (10, 0)
    assert client.request("PUT", f"{path}/confirmation").status_code == 409


def test_a_released_reservation_can_be_made_again(
    client: ServiceClient, stock: Stock
) -> None:
    path = new_path()
    for _ in range(2):
        assert client.request("PUT", path, json=body(P00001=4)).status_code == 200
        assert stock.read("P00001") == (6, 4)
        client.request("DELETE", path)


def test_releasing_an_unknown_reservation_is_fine(client: ServiceClient) -> None:
    assert client.request("DELETE", new_path()).status_code == 204


def test_nothing_is_reserved_if_one_item_is_short(
    client: ServiceClient, stock: Stock
) -> None:
    response = client.request("PUT", new_path(), json=body(P00001=1, P00003=2))
    assert (response.status_code, response.json()["code"]) == (409, "out_of_stock")
    assert (stock.read("P00001"), stock.read("P00003")) == ((10, 0), (1, 0))
    response = client.request("PUT", new_path(), json=body(P00001=1, P99999=1))
    assert (response.status_code, response.json()["code"]) == (409, "unknown_product")


def test_two_buyers_for_the_last_item(client: ServiceClient, stock: Stock) -> None:
    requests = [("PUT", new_path(), body(P00003=1)) for _ in range(2)]
    statuses = [response.status_code for response in client.together(*requests)]
    assert sorted(statuses) == [200, 409]
    assert stock.read("P00003") == (0, 1)


def test_many_buyers_never_oversell_or_block_each_other(
    client: ServiceClient, stock: Stock
) -> None:
    stock.set(P00001=20, P00002=20)
    # Half of them ask in the other order, which could otherwise end in a deadlock.
    orders = [body(P00001=1, P00002=1), body(P00002=1, P00001=1)] * 15
    answers = client.together(*(("PUT", new_path(), order) for order in orders))
    statuses = [response.status_code for response in answers]
    assert (statuses.count(200), statuses.count(409)) == (20, 10)
    assert stock.read("P00001") == stock.read("P00002") == (0, 20)


@pytest.mark.parametrize(
    "request_body",
    [
        {"items": []},
        {"items": [{"product_id": "P00001", "quantity": 1}] * 2},
        {"items": [{"product_id": "P00001", "quantity": 0}]},
        {"items": [{"product_id": "P00001", "quantity": 1, "price_minor": 1}]},
        body(**{f"P{number:05}": 1 for number in range(1, 52)}),
    ],
)
def test_strange_requests_are_refused(
    client: ServiceClient, request_body: dict[str, Any]
) -> None:
    assert client.request("PUT", new_path(), json=request_body).status_code == 422


def test_an_abandoned_reservation_expires(
    shop: ShopTest, postgres: LocalPostgres, shop_database: str, stock: Stock
) -> None:
    values = settings(
        postgres, shop_database, reservation_ttl_s=0.05, expiry_interval_s=0.05
    )
    with ServiceClient(create_app(values, shop.parts)) as client:
        client.request("PUT", new_path(), json=body(P00001=2))
        kept = new_path()
        client.request("PUT", kept, json=body(P00002=2))
        client.request("PUT", f"{kept}/confirmation")

        async def wait() -> None:
            for _ in range(100):
                if shop.events("reservations_expired"):
                    return
                await asyncio.sleep(0.05)

        client.run(wait())
    assert stock.read("P00001") == (10, 0)
    assert stock.read("P00002") == (8, 0)


def test_reserving_uses_a_fixed_number_of_queries(
    client: ServiceClient, shop: ShopTest
) -> None:
    def queries(count: int) -> int:
        before = len(shop.finished_spans())
        items = {f"P{number:05}": 1 for number in range(101, 101 + count)}
        assert client.request("PUT", new_path(), json=body(**items)).is_success
        return len(shop.finished_spans()) - before

    assert queries(1) == queries(40)


def test_an_idle_service_makes_no_traces(
    shop: ShopTest, postgres: LocalPostgres, shop_database: str, stock: Stock
) -> None:
    values = settings(postgres, shop_database, expiry_interval_s=0.02)
    with ServiceClient(create_app(values, shop.parts)) as client:
        client.run(asyncio.sleep(0.2))
    assert not shop.finished_spans()


def test_reads_the_stock_of_a_product(client: ServiceClient) -> None:
    assert client.get("/stock/P00003").json() == {
        "product_id": "P00003",
        "available": 1,
        "reserved": 0,
    }
    assert client.get("/stock/P99999").status_code == 404
