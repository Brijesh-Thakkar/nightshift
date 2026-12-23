"""The checkout service, with a real Postgres and stand-ins for its neighbours."""

import asyncio
import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from local_postgres import LocalPostgres
from shop_testing import ServiceClient, ShopTest, points

from nightshift_shop.services.checkout import (
    STREAM,
    CheckoutSettings,
    create_app,
)

CART = "7d444840-9dc0-41d1-b245-5ffdce74fad2"
ITEMS = [{"product_id": "P00001", "quantity": 2}]
RESERVE, CONFIRM = "PUT inventory", "PUT inventory/confirmation"
RELEASE, PAY = "DELETE inventory", "POST payment"
READ_CART, CLEAR_CART = "GET cart", "DELETE cart"


class Neighbours:
    """Cart, inventory and payment. Each call can be told to refuse, fail or wait."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.requests: list[httpx.Request] = []
        self.items: list[dict[str, Any]] = ITEMS
        self.answers: dict[str, tuple[int, str]] = {}
        self.delays: dict[str, float] = {}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        name = f"{request.method} {request.url.host}"
        if request.url.path.endswith("/confirmation"):
            name += "/confirmation"
        self.calls.append(name)
        self.requests.append(request)
        await asyncio.sleep(self.delays.get(name, 0))
        if name in self.answers:
            status, code = self.answers[name]
            body = {"code": code, "message": "No.", "request_id": "r"}
            return httpx.Response(status, json=body)
        return self.success(name, request)

    def success(self, name: str, request: httpx.Request) -> httpx.Response:
        if name in (RELEASE, CLEAR_CART):
            return httpx.Response(204)
        if name == READ_CART:
            return httpx.Response(200, json={"cart_id": CART, "items": self.items})
        if name == PAY:
            order_id = json.loads(request.content)["order_id"]
            return httpx.Response(200, json={"order_id": order_id, "result": "paid"})
        return httpx.Response(
            200,
            json={
                "reservation_id": request.url.path.split("/")[2],
                "state": "held" if name == RESERVE else "confirmed",
                "lines": [{**item, "price_minor": 500} for item in self.items],
                "total_minor": 1000,
                "currency": "INR",
            },
        )


class Orders:
    """Read the stored orders directly."""

    def __init__(self, url: str) -> None:
        self.url = url

    def query(self, text: str, *values: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.url) as connection:
            cursor = connection.execute(text.encode(), values)
            return cursor.fetchall() if cursor.description else []

    def for_key(self, key: str) -> list[tuple[Any, ...]]:
        return self.query(
            "SELECT order_id::text, status, reason FROM checkout.orders"
            " WHERE idempotency_key = %s",
            key,
        )


@pytest.fixture
def neighbours() -> Neighbours:
    return Neighbours()


@pytest.fixture
def orders(postgres: LocalPostgres, shop_database: str) -> Orders:
    found = Orders(postgres.url("shop_checkout", shop_database))
    # An earlier test may have stopped before its last event was sent.
    found.query("DELETE FROM checkout.outbox")
    return found


@pytest.fixture
def key() -> str:
    return uuid4().hex


def service(
    shop: ShopTest, neighbours: Neighbours, orders: Orders, **more: float
) -> ServiceClient:
    shop.parts.transport = lambda: httpx.MockTransport(neighbours)
    settings = CheckoutSettings.model_validate(
        {
            "database_url": orders.url,
            "redis_url": "redis://unused",
            "cart_url": "http://cart",
            "inventory_url": "http://inventory",
            "payment_url": "http://payment",
            "upstream_timeout_s": 0.2,
            "payment_timeout_s": 0.2,
            "relay_interval_s": 0.02,
            **more,
        }
    )
    return ServiceClient(create_app(settings, shop.parts))


@pytest.fixture
def client(
    shop: ShopTest, neighbours: Neighbours, orders: Orders
) -> Iterator[ServiceClient]:
    with service(shop, neighbours, orders) as client:
        yield client


def order(client: ServiceClient, key: str, **body: str) -> httpx.Response:
    return client.request(
        "POST",
        "/orders",
        json={"cart_id": CART, **body},
        headers={"Idempotency-Key": key},
    )


def published(shop: ShopTest, client: ServiceClient) -> list[dict[str, str]]:
    async def read() -> Any:  # noqa: ANN401
        await asyncio.sleep(0.15)
        return await shop.redis().xrange(STREAM)

    return [fields for _, fields in client.run(read())]


def results(shop: ShopTest) -> dict[object, float]:
    return {labels["result"]: n for labels, n in points(shop.reader, "orders")}


def test_places_an_order(
    client: ServiceClient,
    neighbours: Neighbours,
    orders: Orders,
    shop: ShopTest,
    key: str,
) -> None:
    response = order(client, key, delivery_note="Ring twice")
    assert response.status_code == 201
    body = response.json()
    assert neighbours.calls == [READ_CART, RESERVE, PAY, CONFIRM, CLEAR_CART]
    assert orders.for_key(key) == [(body["order_id"], "placed", None)]
    assert (body["status"], body["payment"], body["total_minor"]) == (
        "placed",
        "paid",
        1000,
    )
    assert client.get(f"/orders/{body['order_id']}").json() == body
    [event] = published(shop, client)
    assert json.loads(event["payload"]) == {
        "type": "order_placed",
        "order_id": body["order_id"],
        "item_count": 2,
        "total_minor": 1000,
        "currency": "INR",
        "payment": "paid",
    }
    assert results(shop) == {"placed": 1}
    [line] = shop.events("order_placed")
    assert line["message"] == "Order placed."
    assert line["fields"]["delivery_note"] == "Ring twice"


def test_the_event_carries_the_trace_of_the_order(
    client: ServiceClient, shop: ShopTest, key: str
) -> None:
    order(client, key)
    [event] = published(shop, client)
    [server] = [span for span in shop.finished_spans() if span.name == "POST /orders"]
    assert server.context is not None
    assert event["traceparent"].split("-")[1] == f"{server.context.trace_id:032x}"


def test_the_trace_reaches_every_neighbour(
    client: ServiceClient, neighbours: Neighbours, shop: ShopTest, key: str
) -> None:
    order(client, key)
    [server] = [span for span in shop.finished_spans() if span.name == "POST /orders"]
    assert server.context is not None
    for name, request in zip(neighbours.calls, neighbours.requests, strict=True):
        header = request.headers.get("traceparent", "")
        assert f"{server.context.trace_id:032x}" in header, name


def test_a_retry_returns_the_same_order(
    client: ServiceClient, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    first, second = order(client, key), order(client, key)
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()
    assert len(orders.for_key(key)) == 1
    assert neighbours.calls.count(PAY) == 1


def test_simultaneous_duplicates_make_one_order(
    client: ServiceClient, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    neighbours.delays[PAY] = 0.1

    async def send() -> list[httpx.Response]:
        headers = {"Idempotency-Key": key}
        return await asyncio.gather(
            *(
                client.http.post("/orders", json={"cart_id": CART}, headers=headers)
                for _ in range(3)
            )
        )

    responses = client.run(send())
    assert sorted(r.status_code for r in responses) == [201, 409, 409]
    codes = {r.json().get("code") for r in responses}
    assert codes == {None, "order_in_progress"}
    assert len(orders.for_key(key)) == 1
    assert neighbours.calls.count(PAY) == 1


def test_a_key_belongs_to_one_request(client: ServiceClient, key: str) -> None:
    order(client, key)
    response = order(client, key, delivery_note="Something else")
    assert (response.status_code, response.json()["code"]) == (422, "key_reused")


@pytest.mark.parametrize("value", [None, "short", "x" * 65, "has spaces in the key"])
def test_a_valid_key_is_needed(client: ServiceClient, value: str | None) -> None:
    headers = {} if value is None else {"Idempotency-Key": value}
    response = client.request(
        "POST", "/orders", json={"cart_id": CART}, headers=headers
    )
    assert response.status_code == 422


def test_an_empty_cart_is_refused(
    client: ServiceClient, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    neighbours.items = []
    response = order(client, key)
    assert (response.status_code, response.json()["code"]) == (409, "cart_empty")
    assert neighbours.calls == [READ_CART]
    assert orders.for_key(key)[0][1:] == ("rejected", "cart_empty")


def test_missing_stock_is_refused_without_a_payment(
    client: ServiceClient, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    neighbours.answers[RESERVE] = (409, "out_of_stock")
    for _ in range(2):
        response = order(client, key)
        assert (response.status_code, response.json()["code"]) == (409, "out_of_stock")
    assert neighbours.calls == [READ_CART, RESERVE]
    assert orders.for_key(key)[0][1:] == ("rejected", "out_of_stock")


def test_a_declined_payment_releases_the_stock(
    client: ServiceClient,
    neighbours: Neighbours,
    orders: Orders,
    shop: ShopTest,
    key: str,
) -> None:
    neighbours.answers[PAY] = (402, "payment_declined")
    for _ in range(2):
        response = order(client, key)
        assert (response.status_code, response.json()["code"]) == (
            402,
            "payment_declined",
        )
    assert neighbours.calls == [READ_CART, RESERVE, PAY, RELEASE]
    assert orders.for_key(key)[0][1:] == ("rejected", "payment_declined")
    assert published(shop, client) == []
    assert results(shop) == {"payment_declined": 1}


@pytest.mark.parametrize("step", [RESERVE, PAY, CONFIRM])
@pytest.mark.parametrize("problem", ["refuses", "waits"])
def test_a_failed_step_releases_the_stock(
    client: ServiceClient,
    neighbours: Neighbours,
    orders: Orders,
    shop: ShopTest,
    key: str,
    step: str,
    problem: str,
) -> None:
    if problem == "refuses":
        neighbours.answers[step] = (503, "unavailable")
    else:
        neighbours.delays[step] = 5
    response = order(client, key)
    assert response.status_code == (503 if problem == "refuses" else 504)
    assert neighbours.calls[-1] == RELEASE
    assert neighbours.calls.count(PAY) <= 1
    assert orders.for_key(key)[0][1] == "failed"
    assert published(shop, client) == []
    assert results(shop) == {"error": 1}

    # The same key can be used again, and continues the same order.
    order_id = orders.for_key(key)[0][0]
    neighbours.answers.clear()
    neighbours.delays.clear()
    retried = order(client, key)
    assert (retried.status_code, retried.json()["order_id"]) == (201, order_id)
    assert len(orders.for_key(key)) == 1


def test_a_failed_release_is_logged_and_retried(
    client: ServiceClient, neighbours: Neighbours, shop: ShopTest, key: str
) -> None:
    neighbours.answers[PAY] = (503, "unavailable")
    neighbours.answers[RELEASE] = (503, "unavailable")
    assert order(client, key).status_code == 503
    assert neighbours.calls.count(RELEASE) == 3
    [line] = shop.events("stock_release_failed")
    assert line["severity"] == "ERROR"


def test_stock_is_released_when_the_order_cannot_be_stored(
    client: ServiceClient,
    neighbours: Neighbours,
    postgres: LocalPostgres,
    shop_database: str,
    key: str,
) -> None:
    owner = Orders(postgres.url("shop_owner", shop_database))
    owner.query("REVOKE INSERT ON checkout.outbox FROM shop_checkout")
    try:
        assert order(client, key).status_code == 500
    finally:
        owner.query("GRANT INSERT ON checkout.outbox TO shop_checkout")
    assert neighbours.calls == [READ_CART, RESERVE, PAY, CONFIRM, RELEASE]
    assert order(client, key).status_code == 201


def test_the_whole_order_has_a_time_limit(
    shop: ShopTest, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    neighbours.delays = dict.fromkeys([READ_CART, RESERVE, PAY], 0.15)
    with service(shop, neighbours, orders, deadline_s=0.35) as client:
        response = order(client, key)
    assert (response.status_code, response.json()["code"]) == (504, "timeout")
    assert neighbours.calls[-1] == RELEASE


def test_an_abandoned_order_can_be_taken_over(
    client: ServiceClient, neighbours: Neighbours, orders: Orders, key: str
) -> None:
    neighbours.answers[PAY] = (503, "unavailable")
    order(client, key)
    neighbours.answers.clear()
    abandoned = orders.for_key(key)[0][0]
    change = "UPDATE checkout.orders SET status = 'pending', lease_until = now()"
    orders.query(f"{change} + interval '1 minute' WHERE idempotency_key = %s", key)
    assert order(client, key).status_code == 409
    orders.query(f"{change} WHERE idempotency_key = %s", key)
    retried = order(client, key)
    assert (retried.status_code, retried.json()["order_id"]) == (201, abandoned)


def test_events_wait_for_redis(client: ServiceClient, shop: ShopTest, key: str) -> None:
    shop.redis_server.connected = False
    assert order(client, key).status_code == 201
    client.run(asyncio.sleep(0.1))
    assert client.get("/ready").status_code == 200
    shop.redis_server.connected = True
    client.run(asyncio.sleep(1))
    assert len(published(shop, client)) == 1


def test_an_order_survives_a_cart_that_cannot_be_cleared(
    client: ServiceClient, neighbours: Neighbours, key: str
) -> None:
    neighbours.answers[CLEAR_CART] = (503, "unavailable")
    assert order(client, key).status_code == 201


def test_an_idle_service_makes_no_traces(client: ServiceClient, shop: ShopTest) -> None:
    client.run(asyncio.sleep(0.2))
    assert not shop.finished_spans()


def test_an_unknown_order(client: ServiceClient) -> None:
    assert client.get(f"/orders/{uuid4()}").status_code == 404
