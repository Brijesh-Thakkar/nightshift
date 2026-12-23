"""The gateway, with a stand-in for the services behind it."""

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from shop_testing import ServiceClient, ShopTest

from nightshift_shop.services.gateway import GatewaySettings, create_app

CART = "7d444840-9dc0-41d1-b245-5ffdce74fad2"
KEY = {"Idempotency-Key": "k" * 32}
PRODUCT = {
    "product_id": "P00001", "name": "Rice", "category": "staples",
    "description": "Rice.", "price_minor": 500, "currency": "INR",
}  # fmt: skip
ORDER = {
    "order_id": CART, "status": "placed", "payment": "paid",
    "lines": [{"product_id": "P00001", "quantity": 1, "price_minor": 500}],
    "total_minor": 500, "currency": "INR",
}  # fmt: skip
CART_BODY = {"cart_id": CART, "items": [{"product_id": "P00001", "quantity": 1}]}

ROUTES: list[tuple[str, str, Any, str, str, int, Any]] = [
    ("GET", "/api/products?q=rice&limit=5", None, "catalog",
     "/products?limit=5&offset=0&q=rice", 200, {"items": [PRODUCT]}),
    ("GET", "/api/products/P00001", None, "catalog", "/products/P00001", 200, PRODUCT),
    ("GET", f"/api/carts/{CART}", None, "cart", f"/carts/{CART}", 200, CART_BODY),
    ("DELETE", f"/api/carts/{CART}", None, "cart", f"/carts/{CART}", 204, None),
    ("PUT", f"/api/carts/{CART}/items/P00001", {"quantity": 1}, "cart",
     f"/carts/{CART}/items/P00001", 200, CART_BODY),
    ("DELETE", f"/api/carts/{CART}/items/P00001", None, "cart",
     f"/carts/{CART}/items/P00001", 200, CART_BODY),
    ("POST", "/api/orders", {"cart_id": CART}, "checkout", "/orders", 201, ORDER),
    ("GET", f"/api/orders/{CART}", None, "checkout", f"/orders/{CART}", 200, ORDER),
]  # fmt: skip


class Behind:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: Any = None
        self.delay = 0.0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        if self.body is None:
            return httpx.Response(self.status)
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def behind() -> Behind:
    return Behind()


@pytest.fixture
def client(shop: ShopTest, behind: Behind) -> Iterator[ServiceClient]:
    shop.parts.transport = lambda: httpx.MockTransport(behind)
    settings = GatewaySettings.model_validate(
        {
            "catalog_url": "http://catalog",
            "cart_url": "http://cart",
            "checkout_url": "http://checkout",
            "upstream_timeout_s": 0.1,
            "checkout_timeout_s": 0.1,
        }
    )
    with ServiceClient(create_app(settings, shop.parts)) as client:
        yield client


@pytest.mark.parametrize("route", ROUTES, ids=lambda route: f"{route[0]} {route[1]}")
def test_routes(
    client: ServiceClient,
    behind: Behind,
    route: tuple[str, str, Any, str, str, int, Any],
) -> None:
    method, path, body, host, target, status, answer = route
    behind.status, behind.body = status, answer
    response = client.request(method, path, json=body, headers=KEY)
    assert response.status_code == status
    assert (response.json() if answer else None) == answer
    [request] = behind.requests
    assert (request.method, request.url.host) == (method, host)
    assert request.url.raw_path.decode() == target
    assert request.headers["x-request-id"] == response.headers["x-request-id"]
    if method == "POST":
        assert request.headers["idempotency-key"] == KEY["Idempotency-Key"]


@pytest.mark.parametrize(
    "path", ["/products", "/api/stock/P00001", "/api/payments", "/api/reservations/1"]
)
def test_nothing_else_is_public(
    client: ServiceClient, behind: Behind, path: str
) -> None:
    assert client.get(path).status_code == 404
    assert behind.requests == []


def test_a_refusal_is_passed_on(client: ServiceClient, behind: Behind) -> None:
    behind.status = 402
    refusal = {"code": "payment_declined", "message": "Declined."}
    behind.body = {**refusal, "request_id": "x"}
    response = client.request(
        "POST", "/api/orders", json={"cart_id": CART}, headers=KEY
    )
    assert response.status_code == 402
    request_id = response.headers["x-request-id"]
    assert response.json() == {**refusal, "request_id": request_id}


def test_an_order_is_never_sent_twice(client: ServiceClient, behind: Behind) -> None:
    behind.status = 503
    response = client.request(
        "POST", "/api/orders", json={"cart_id": CART}, headers=KEY
    )
    assert (response.status_code, len(behind.requests)) == (503, 1)


def test_a_failed_read_is_repeated(client: ServiceClient, behind: Behind) -> None:
    behind.status = 503
    assert client.get("/api/products/P00001").status_code == 503
    assert len(behind.requests) == 3


def test_a_slow_service_is_cut_off(client: ServiceClient, behind: Behind) -> None:
    behind.delay = 5
    response = client.get("/api/products/P00001")
    assert (response.status_code, response.json()["code"]) == (504, "timeout")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/products/P1", None),
        ("GET", "/api/carts/none", None),
        ("PUT", f"/api/carts/{CART}/items/P00001", {"quantity": 21}),
        ("POST", "/api/orders", {"cart_id": CART, "delivery_note": "x" * 201}),
        ("POST", "/api/orders", {"cart_id": CART, "total_minor": 1}),
    ],
)
def test_bad_input_stops_here(
    client: ServiceClient, behind: Behind, method: str, path: str, body: object
) -> None:
    assert client.request(method, path, json=body, headers=KEY).status_code == 422
    assert behind.requests == []
