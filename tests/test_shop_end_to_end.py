"""The whole shop as eight processes: one order, one trace, and a clean stop."""

import json
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import redis
from shop import SERVICES, Shop, free_ports, running_shop
from shop_words import revealing_words
from telemetry_receiver import Received, telemetry_receiver

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "lab" / "services" / "log_templates.json"
PRODUCT = "P00007"
NOTE = "Leave it with the neighbour"
SETTINGS = {
    "SHOP_DECLINE_PERCENT": "0",
    "SHOP_RESPONSE_MS": "20",
    # Often enough to be measured during this short run.
    "SHOP_LAG_INTERVAL_S": "0.2",
}
# Far above normal use. The lab's whole budget is 8 GB (LAB-02).
MEMORY_LIMIT_MB = 200


@dataclass
class Run:
    """What one shopping trip left behind, collected after the shop stopped."""

    received: Received
    lines: list[dict[str, Any]]
    order: dict[str, Any]
    repeated: dict[str, Any]
    stock_before: dict[str, Any]
    stock_after: dict[str, Any]
    notification: dict[str, Any]
    memory: dict[str, float]
    exit_codes: dict[str, int | None]
    shop: Shop


def wait_for[T](read: Callable[[], T | None], what: str) -> T:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail(f"timed out waiting for {what}")


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> Run:
    log = tmp_path_factory.mktemp("shop") / "log"
    with telemetry_receiver() as received:
        endpoint = f"http://127.0.0.1:{received.port}"
        with (
            log.open("wb") as output,
            running_shop(
                output=output,
                otlp_endpoint=endpoint,
                settings=SETTINGS,
            ) as shop,
            httpx.Client(base_url=shop.url("gateway"), trust_env=False) as client,
            httpx.Client(base_url=shop.url("inventory"), trust_env=False) as inventory,
        ):
            before = inventory.get(f"/stock/{PRODUCT}").json()
            cart = f"/api/carts/{uuid4()}"
            found = client.get("/api/products", params={"q": "bananas"}).json()
            assert PRODUCT in {item["product_id"] for item in found["items"]}
            added = client.put(f"{cart}/items/{PRODUCT}", json={"quantity": 2})
            assert added.status_code == 200, added.text
            body = {"cart_id": cart.rpartition("/")[2], "delivery_note": NOTE}
            headers = {"Idempotency-Key": uuid4().hex}
            placed = client.post("/api/orders", json=body, headers=headers)
            assert placed.status_code == 201, placed.text
            repeated = client.post("/api/orders", json=body, headers=headers)
            assert client.get(cart).json()["items"] == []
            order = placed.json()
            store = redis.Redis(port=shop.redis_port, decode_responses=True)
            notification = wait_for(
                lambda: store.get(f"notification:{order['order_id']}"),
                "the notification",
            )
            store.close()
            stored = client.get(f"/api/orders/{order['order_id']}").json()
            assert stored == order
            after = inventory.get(f"/stock/{PRODUCT}").json()
            memory = shop.memory_mb()
        # The services send what they still have when they stop.
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    return Run(
        received=received,
        lines=lines,
        order=order,
        repeated=repeated.json(),
        stock_before=before,
        stock_after=after,
        notification=json.loads(str(notification)),
        memory=memory,
        exit_codes=shop.exit_codes(),
        shop=shop,
    )


def test_no_outgoing_connection_can_take_a_chosen_port() -> None:
    """Linux picks the ports of outgoing connections from this range."""
    limits = Path("/proc/sys/net/ipv4/ip_local_port_range").read_text()
    ports = free_ports(50)
    assert len(set(ports)) == 50
    assert max(ports) < int(limits.split()[0])


def test_the_order_the_stock_and_the_notification_agree(run: Run) -> None:
    assert (run.order["status"], run.order["payment"]) == ("placed", "paid")
    [line] = run.order["lines"]
    assert (line["product_id"], line["quantity"]) == (PRODUCT, 2)
    assert run.order["total_minor"] == 2 * line["price_minor"]
    assert run.repeated == run.order
    assert run.stock_after == {
        **run.stock_before,
        "available": run.stock_before["available"] - 2,
        "reserved": 0,
    }
    assert run.notification["order_id"] == run.order["order_id"]
    assert run.notification["total_minor"] == run.order["total_minor"]


def test_one_unbroken_trace_follows_the_order(run: Run) -> None:
    spans = run.received.spans()
    # The same order was sent twice. Only the first one was paid for.
    [charge] = [span for span in spans if span.name == "POST /charges"]
    trace = {s.span_id: s for s in spans if s.trace_id == charge.trace_id}
    [first] = [s for s in trace.values() if s.name == "POST /api/orders"]
    assert (first.service, first.parent_id) == ("gateway", "")
    assert {span.service for span in trace.values()} == {
        "gateway",
        "checkout",
        "cart",
        "inventory",
        "payment",
        "payment-provider",
    }
    broken = [s for s in trace.values() if s.parent_id not in {*trace, ""}]
    assert broken == []
    assert [s for s in trace.values() if not s.parent_id] == [first]

    def callers(name: str) -> list[str]:
        """Follow the parents of a span up to the gateway, naming each service."""
        [span] = [s for s in trace.values() if s.name == name]
        path = [span.service]
        while span.parent_id:
            span = trace[span.parent_id]
            if path[-1] != span.service:
                path.append(span.service)
        return path

    assert callers("POST /charges") == [
        "payment-provider",
        "payment",
        "checkout",
        "gateway",
    ]
    [sent] = [s for s in trace.values() if s.name == "publish orders.events"]
    [handled] = [s for s in spans if s.name == "process orders.events"]
    assert handled.service == "notifier"
    assert handled.trace_id != first.trace_id
    assert handled.linked_spans == (sent.span_id,)


def test_every_service_sends_all_three_signals(run: Run) -> None:
    names = run.received.metric_names()
    events = run.received.log_events()
    assert set(names) == set(events) == set(SERVICES)
    for service in SERVICES:
        assert "process.memory.usage" in names[service]
        assert {"service_started", "service_stopped"} <= events[service]
    assert {
        "http.server.requests",
        "http.server.request.duration",
        "http.client.request.duration",
    } <= names["gateway"]
    assert {"orders", "db.client.connection.pending_requests"} <= names["checkout"]
    assert "cache.requests" in names["catalog"]
    assert "messaging.consumer.lag" in names["notifier"]


def test_no_metric_label_holds_an_id(run: Run) -> None:
    text = "".join(str(request) for request in run.received.metrics)
    assert "/orders/{order_id}" in text
    for value in (PRODUCT, run.order["order_id"], "bananas", NOTE):
        assert value not in text


def test_every_line_matches_a_template_and_a_trace(run: Run) -> None:
    catalogue = json.loads(TEMPLATES.read_text(encoding="utf-8"))
    templates = {item["event"]: item for item in catalogue["templates"]}
    traces = {span.trace_id for span in run.received.spans()}
    assert {line["service"] for line in run.lines} == set(SERVICES)
    for line in run.lines:
        template = templates[line["event"]]
        assert line["message"] == template["message"]
        assert set(line["fields"]) <= set(template["fields"])
        if line["event"] == "request_handled":
            assert line["trace_id"] in traces
    [placed] = [line for line in run.lines if line["event"] == "order_placed"]
    assert placed["fields"]["delivery_note"] == NOTE


def test_nothing_that_was_sent_reveals_an_incident_or_an_address(run: Run) -> None:
    received = run.received
    requests = (*received.traces, *received.metrics, *received.logs)
    sent = "".join(str(request) for request in requests)
    text = sent + json.dumps(run.lines)
    assert not revealing_words(text)
    assert "postgresql://" not in text
    assert "redis://" not in text


def test_nothing_went_wrong(run: Run) -> None:
    bad = [line for line in run.lines if line["severity"] != "INFO"]
    assert bad == []


def test_every_process_stops_cleanly_and_leaves_nothing(run: Run) -> None:
    assert run.exit_codes == dict.fromkeys(SERVICES, 0)
    assert not run.shop.folder.exists()
    for port in (*run.shop.ports.values(), run.shop.redis_port):
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_each_process_stays_small(run: Run) -> None:
    print()
    for name, size in run.memory.items():
        print(f"{name}: {size:.0f} MB")
    assert set(run.memory) == set(SERVICES)
    assert max(run.memory.values()) < MEMORY_LIMIT_MB
