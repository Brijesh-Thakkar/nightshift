"""The payment service and the payment provider."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from shop_testing import ServiceClient, ShopTest, points

from nightshift_shop.services import payment, payment_provider

ORDER = "7d444840-9dc0-41d1-b245-5ffdce74fad2"
PAYMENT = {"order_id": ORDER, "amount_minor": 12_300, "currency": "INR"}


class Provider:
    """Answers as the provider would, or as told."""

    def __init__(self, status: int = 200, result: str = "approved") -> None:
        self.status = status
        self.result = result
        self.delay = 0.0
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        body = {"charge_id": "c" * 32, "status": self.result}
        return httpx.Response(self.status, json=body)


def service(
    shop: ShopTest, provider: Provider, flags: Path | None = None, **more: float
) -> ServiceClient:
    shop.parts.transport = lambda: httpx.MockTransport(provider)
    settings = payment.PaymentSettings.model_validate(
        {
            "provider_url": "http://provider",
            "redis_url": "redis://unused",
            "flags_file": flags,
            "flags_interval_s": 0.01,
            **more,
        }
    )
    return ServiceClient(payment.create_app(settings, shop.parts))


def pay(client: ServiceClient) -> httpx.Response:
    return client.request("POST", "/payments", json=PAYMENT)


def test_an_approved_payment(shop: ShopTest) -> None:
    provider = Provider()
    with service(shop, provider) as client:
        response = pay(client)
    assert response.json() == {"order_id": ORDER, "result": "paid"}
    [request] = provider.requests
    assert request.headers["idempotency-key"] == ORDER
    assert json.loads(request.content) == {"amount_minor": 12_300, "currency": "INR"}
    assert points(shop.reader, "payments") == [({"result": "paid"}, 1)]


def test_a_declined_payment(shop: ShopTest) -> None:
    with service(shop, Provider(result="declined")) as client:
        response = pay(client)
    assert (response.status_code, response.json()["code"]) == (402, "payment_declined")


def test_a_failing_provider_is_asked_only_once(shop: ShopTest) -> None:
    provider = Provider(status=503)
    with service(shop, provider) as client:
        response = pay(client)
    assert (response.status_code, response.json()["code"]) == (503, "unavailable")
    assert len(provider.requests) == 1
    assert points(shop.reader, "payments") == [({"result": "error"}, 1)]


def test_a_slow_provider_is_cut_off(shop: ShopTest) -> None:
    provider = Provider()
    provider.delay = 5
    with service(shop, provider, provider_timeout_s=0.1) as client:
        response = pay(client)
    assert (response.status_code, response.json()["code"]) == (504, "timeout")
    assert len(provider.requests) == 1


def test_the_flag_queues_payments_until_it_is_turned_off(
    shop: ShopTest, tmp_path: Path
) -> None:
    flags = tmp_path / "flags.json"
    flags.write_text('{"payment_fallback": true}')
    provider = Provider(status=503)
    with service(shop, provider, flags) as client:
        for _ in range(2):  # The same order is queued once.
            assert pay(client).json() == {"order_id": ORDER, "result": "queued"}
        assert provider.requests == []

        async def queued() -> Any:  # noqa: ANN401
            return await shop.redis().xrange(payment.QUEUE)

        [(_, fields)] = client.run(queued())
        assert json.loads(fields["payload"]) == PAYMENT
        assert fields["traceparent"].startswith("00-")
        flags.write_text('{"payment_fallback": false}')
        client.run(asyncio.sleep(0.1))
        assert pay(client).status_code == 503
        assert len(provider.requests) == 1


@pytest.mark.parametrize(
    "change", [{"amount_minor": 0}, {"amount_minor": "1"}, {"order_id": "1"}, {"x": 1}]
)
def test_strange_payments_are_refused(
    shop: ShopTest, change: dict[str, object]
) -> None:
    with service(shop, Provider()) as client:
        response = client.request("POST", "/payments", json={**PAYMENT, **change})
    assert response.status_code == 422


def provider_client(shop: ShopTest, **settings: float) -> ServiceClient:
    values = payment_provider.ProviderSettings.model_validate(settings)
    return ServiceClient(payment_provider.create_app(values, shop.parts))


def charge(client: ServiceClient, key: str) -> httpx.Response:
    body = {"amount_minor": 500, "currency": "INR"}
    headers = {"Idempotency-Key": key}
    return client.request("POST", "/charges", json=body, headers=headers)


def test_the_provider_repeats_its_answer_for_a_key(shop: ShopTest) -> None:
    with provider_client(shop, response_ms=0, decline_percent=50) as client:
        for key in (str(uuid4()) for _ in range(20)):
            assert charge(client, key).json() == charge(client, key).json()


@pytest.mark.parametrize(
    ("percent", "matches"),
    [
        (0, lambda count: count == 0),
        (100, lambda count: count == 200),
        (25, lambda count: 25 <= count <= 80),
    ],
)
def test_the_provider_declines_about_as_often_as_set(
    shop: ShopTest, percent: float, matches: Callable[[int], bool]
) -> None:
    with provider_client(shop, response_ms=0, decline_percent=percent) as client:
        answers = [
            charge(client, f"order-key-{number:08}").json()["status"]
            for number in range(200)
        ]
    assert matches(answers.count("declined"))


def test_the_provider_takes_as_long_as_set(shop: ShopTest) -> None:
    with provider_client(shop, response_ms=100, decline_percent=0) as client:
        assert 0.07 < charge(client, "k" * 16).elapsed.total_seconds() < 0.6


def test_the_provider_needs_a_key(shop: ShopTest) -> None:
    with provider_client(shop, response_ms=0) as client:
        assert charge(client, "short").status_code == 422
        body = {"amount_minor": 500, "currency": "INR"}
        assert client.request("POST", "/charges", json=body).status_code == 422
