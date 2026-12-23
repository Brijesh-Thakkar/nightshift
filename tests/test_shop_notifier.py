"""The notifier, which must handle events in order and never skip one."""

import asyncio
import json
import time
from typing import Any
from uuid import uuid4

import pytest
from shop_testing import ServiceClient, ShopTest, points

from nightshift_shop.services.notifier import (
    GROUP,
    STREAM,
    NotifierSettings,
    create_app,
)
from nightshift_shop.telemetry import DELIVERY_BUCKETS


def service(shop: ShopTest, **more: float) -> ServiceClient:
    settings = NotifierSettings.model_validate(
        {
            "redis_url": "redis://unused",
            "retry_base_s": 0.01,
            "retry_cap_s": 0.05,
            "block_ms": 20,
            "lag_interval_s": 0.02,
            **more,
        }
    )
    return ServiceClient(create_app(settings, shop.parts))


def event(order_id: str, **change: object) -> dict[Any, Any]:
    body: dict[str, object] = {
        "type": "order_placed",
        "order_id": order_id,
        "item_count": 1,
        "total_minor": 500,
        "currency": "INR",
        "payment": "paid",
        **change,
    }
    return {"payload": json.dumps(body)}


async def send(shop: ShopTest, *events: dict[Any, Any]) -> list[str]:
    redis = shop.redis()
    return [str(await redis.xadd(STREAM, fields)) for fields in events]


def sent(shop: ShopTest) -> list[str]:
    return [line["fields"]["order_id"] for line in shop.events("notification_sent")]


def ids(count: int) -> list[str]:
    return [str(uuid4()) for _ in range(count)]


def test_notifies_in_order(shop: ShopTest) -> None:
    orders = ids(5)
    with service(shop) as client:
        client.run(send(shop, *(event(order) for order in orders)))
        client.run(asyncio.sleep(0.2))
        assert sent(shop) == orders

        async def state() -> tuple[Any, Any]:
            redis = shop.redis()
            stored = await redis.get(f"notification:{orders[0]}")
            return stored, await redis.xpending(STREAM, GROUP)

        stored, pending = client.run(state())
    assert json.loads(stored)["order_id"] == orders[0]
    assert pending["pending"] == 0


def test_events_from_before_the_start_are_handled(shop: ShopTest) -> None:
    orders = ids(2)
    asyncio.run(send(shop, *(event(order) for order in orders)))
    with service(shop) as client:
        client.run(asyncio.sleep(0.2))
    assert sent(shop) == orders


@pytest.mark.parametrize(
    "bad",
    [
        {"payload": "{"},
        {"other": "1"},
        event("not-an-id"),
        event(str(uuid4()), item_count="1"),
        event(str(uuid4()), extra=1),
    ],
)
def test_a_failing_event_is_retried_and_never_skipped(
    shop: ShopTest, bad: dict[Any, Any]
) -> None:
    before, after = ids(2)
    with service(shop) as client:
        [_, stuck, _] = client.run(send(shop, event(before), bad, event(after)))
        client.run(asyncio.sleep(0.5))
        assert sent(shop) == [before]
        failures = shop.events("event_failed")
        assert len(failures) >= 4
        assert {line["fields"]["message_id"] for line in failures} == {stuck}
        attempts = [line["fields"]["attempt"] for line in failures]
        assert attempts == list(range(1, len(failures) + 1))
        [(_, lag)] = points(shop.reader, "messaging.consumer.lag")
        assert lag == 2
        assert client.get("/live").status_code == 200

        # Once someone takes the event away, the next ones are handled.
        async def take_away() -> None:
            await shop.redis().xack(STREAM, GROUP, stuck)

        client.run(take_away())
        client.run(asyncio.sleep(0.3))
        assert sent(shop) == [before, after]
        [(_, lag)] = points(shop.reader, "messaging.consumer.lag")
        assert lag == 0


def test_waits_grow_up_to_a_limit(
    shop: ShopTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: list[float] = []

    def shortest(low: float, high: float) -> float:
        limits.append(round(high, 3))
        return low

    monkeypatch.setattr("nightshift_shop.retry.RANDOM.uniform", shortest)
    with service(shop) as client:
        client.run(send(shop, {"payload": "{"}))
        client.run(asyncio.sleep(0.2))
    assert limits[:5] == [0.01, 0.02, 0.04, 0.05, 0.05]


def test_a_failing_event_is_continued_after_a_restart(shop: ShopTest) -> None:
    order = ids(1)[0]
    with service(shop) as client:
        [stuck, _] = client.run(send(shop, {"payload": "{"}, event(order)))
        client.run(asyncio.sleep(0.1))
    shop.log.truncate(0)
    shop.log.seek(0)
    with service(shop) as client:
        client.run(asyncio.sleep(0.2))
    assert shop.events("event_failed")[0]["fields"]["message_id"] == stuck
    assert sent(shop) == []


def test_a_repeated_event_notifies_once(shop: ShopTest) -> None:
    order = ids(1)[0]
    with service(shop) as client:
        client.run(send(shop, event(order), event(order)))
        client.run(asyncio.sleep(0.2))
    assert sent(shop) == [order]


def test_an_event_removed_from_the_stream_does_not_block(shop: ShopTest) -> None:
    order = ids(1)[0]
    with service(shop) as client:
        [gone, _] = client.run(send(shop, {"payload": "{"}, event(order)))
        client.run(asyncio.sleep(0.1))

        async def remove() -> None:
            await shop.redis().xdel(STREAM, gone)

        client.run(remove())
        client.run(asyncio.sleep(0.3))
    assert sent(shop) == [order]
    assert len(shop.events("event_missing")) == 1


def test_continues_when_redis_comes_back(shop: ShopTest) -> None:
    order = ids(1)[0]
    with service(shop) as client:
        shop.redis_server.connected = False
        client.run(asyncio.sleep(0.1))
        assert client.get("/ready").status_code == 503
        assert client.get("/live").status_code == 200
        shop.redis_server.connected = True
        client.run(send(shop, event(order)))
        client.run(asyncio.sleep(0.4))
    assert sent(shop) == [order]
    assert shop.events("redis_failed")


def test_an_idle_service_makes_no_traces(shop: ShopTest) -> None:
    with service(shop) as client:
        client.run(asyncio.sleep(0.2))
    assert not shop.finished_spans()


def test_its_trace_links_to_the_order(shop: ShopTest) -> None:
    trace_id, span_id = "a" * 32, "b" * 16
    fields = {**event(ids(1)[0]), "traceparent": f"00-{trace_id}-{span_id}-01"}
    with service(shop) as client:
        client.run(send(shop, fields))
        client.run(asyncio.sleep(0.2))
    [span] = [s for s in shop.finished_spans() if s.name == f"process {STREAM}"]
    assert span.parent is None
    [link] = span.links
    assert f"{link.context.trace_id:032x}" == trace_id
    assert f"{link.context.span_id:016x}" == span_id
    assert span.context is not None
    [line] = shop.events("notification_sent")
    assert line["trace_id"] == f"{span.context.trace_id:032x}"


def test_measures_the_time_since_the_event_was_sent(shop: ShopTest) -> None:
    async def send_old() -> None:
        minute_ago = round((time.time() - 60) * 1000)
        [order] = ids(1)
        await shop.redis().xadd(STREAM, event(order), id=f"{minute_ago}-0")

    asyncio.run(send_old())
    with service(shop) as client:
        client.run(send(shop, event(ids(1)[0])))
        client.run(asyncio.sleep(0.2))
    assert points(shop.reader, "messaging.delivery.duration") == [({}, 2)]
    # The objective counts what arrived within 30 seconds, so that must be a boundary.
    late = [bound for bound in DELIVERY_BUCKETS if bound > 30]
    assert 30 in DELIVERY_BUCKETS and late


def test_an_event_that_fails_has_no_delivery_time(shop: ShopTest) -> None:
    with service(shop) as client:
        client.run(send(shop, {"payload": "{"}))
        client.run(asyncio.sleep(0.1))
    assert points(shop.reader, "messaging.delivery.duration") == []
