"""What every shop service does with a request, apart from its own work."""

import json
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from shop_testing import ServiceClient, ShopTest, points

from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.runtime import Runtime
from nightshift_shop.settings import ServiceSettings

INTERNAL_ID = "0123456789abcdef0123456789abcdef"


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str


def small_service(
    shop: ShopTest, *, public: bool = False, ready: list[Exception] | None = None
) -> ServiceClient:
    runtime = Runtime("cart", ServiceSettings(), shop.parts, public=public)
    router = APIRouter()

    async def check() -> None:
        if ready:
            raise ready[0]

    runtime.checks["store"] = check

    @router.get("/items/{item_id}")
    async def read(item_id: str) -> Item:
        if item_id == "broken":
            raise RuntimeError("hunter2 in /srv/secret.py")
        if item_id == "taken":
            raise ServiceError(409, ErrorCode.CONFLICT, "Already taken.")
        return Item(name=item_id)

    @router.post("/items")
    async def write(item: Item) -> Item:
        return item

    return ServiceClient(runtime.app(router))


@pytest.fixture
def client(shop: ShopTest) -> Iterator[ServiceClient]:
    with small_service(shop) as client:
        yield client


def test_every_answer_has_a_request_id(client: ServiceClient) -> None:
    first, second = client.get("/items/a"), client.get("/items/a")
    ids = {first.headers["x-request-id"], second.headers["x-request-id"]}
    assert len(ids) == 2
    assert all(len(value) == 32 for value in ids)


def test_an_inner_service_keeps_a_valid_request_id(client: ServiceClient) -> None:
    kept = client.get("/items/a", headers={"X-Request-ID": INTERNAL_ID})
    assert kept.headers["x-request-id"] == INTERNAL_ID
    forged = client.get("/items/a", headers={"X-Request-ID": "x" * 32})
    assert forged.headers["x-request-id"] != "x" * 32


def test_the_public_service_ignores_ids_from_a_client(shop: ShopTest) -> None:
    trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    headers = {"X-Request-ID": INTERNAL_ID, "traceparent": trace, "baggage": "a=b"}
    with small_service(shop, public=True) as client:
        response = client.get("/items/a", headers=headers)
    assert response.headers["x-request-id"] != INTERNAL_ID
    [span] = shop.finished_spans()
    assert span.context is not None
    assert (span.parent, f"{span.context.trace_id:032x}" == "a" * 32) == (None, False)


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/items/broken", 500, "internal_error"),
        ("/items/taken", 409, "conflict"),
        ("/nothing", 404, "not_found"),
    ],
)
def test_errors_have_one_shape_and_no_details(
    client: ServiceClient, shop: ShopTest, path: str, status: int, code: str
) -> None:
    response = client.get(path)
    body = response.json()
    assert (response.status_code, body["code"]) == (status, code)
    assert set(body) == {"code", "message", "request_id"}
    assert body["request_id"] == response.headers["x-request-id"]
    assert "hunter2" not in response.text + shop.log.getvalue()


def test_an_unhandled_error_is_logged_by_class(
    client: ServiceClient, shop: ShopTest
) -> None:
    client.get("/items/broken")
    [line] = shop.events("unhandled_error")
    assert line["fields"] == {"error_type": "RuntimeError"}


def test_validation_errors_do_not_repeat_the_input(client: ServiceClient) -> None:
    for body in ({"name": 1}, {"name": "a", "extra": "hunter2"}, ["hunter2"]):
        response = client.request("POST", "/items", json=body)
        assert (response.status_code, response.json()["code"]) == (
            422,
            "invalid_request",
        )
        assert "hunter2" not in response.text


def test_a_large_body_is_refused(client: ServiceClient) -> None:
    large = client.request("POST", "/items", json={"name": "x" * 20_000})
    assert large.status_code == 413

    async def stream() -> AsyncIterator[bytes]:
        for _ in range(30):
            yield b"x" * 1000

    response = client.request("POST", "/items", content=stream())
    assert response.status_code == 413
    assert response.json()["code"] == "too_large"


def test_metrics_and_logs_use_the_route_template(
    client: ServiceClient, shop: ShopTest
) -> None:
    client.get("/items/private-id")
    client.get("/items/broken")
    client.get("/wp-admin/private-path")
    client.request("MADEUP", "/items/private-id")
    requests = points(shop.reader, "http.server.requests")
    routes = {
        (labels["http.request.method"], labels["http.route"]) for labels, _ in requests
    }
    assert routes == {
        ("GET", "/items/{item_id}"),
        ("GET", "unmatched"),
        ("OTHER", "/items/{item_id}"),
    }
    [(labels, count)] = points(shop.reader, "http.server.errors")
    assert (labels["http.route"], count) == ("/items/{item_id}", 1)
    durations = points(shop.reader, "http.server.request.duration")
    assert sum(value for _, value in durations) == 4
    assert "private" not in shop.log.getvalue()
    line = shop.events("request_handled")[0]
    fields = line["fields"]
    assert (fields["method"], fields["route"], fields["status"]) == (
        "GET",
        "/items/{item_id}",
        200,
    )
    names = {span.name for span in shop.finished_spans()}
    assert names == {"GET /items/{item_id}", "GET unmatched", "OTHER /items/{item_id}"}


def test_only_the_public_service_logs_the_user_agent(shop: ShopTest) -> None:
    for public in (False, True):
        with small_service(shop, public=public) as client:
            client.get("/items/a", headers={"User-Agent": "Shopper/1.0"})
    inner, outer = shop.events("request_handled")
    assert "user_agent" not in inner["fields"]
    assert outer["fields"]["user_agent"] == "Shopper/1.0"


def test_health_checks_are_quiet(shop: ShopTest) -> None:
    failure: list[Exception] = []
    with small_service(shop, ready=failure) as client:
        assert client.get("/live").status_code == 200
        assert client.get("/ready").status_code == 200
        failure.append(OSError("hunter2"))
        assert client.get("/live").status_code == 200
        response = client.get("/ready")
        assert (response.status_code, response.json()["code"]) == (503, "unavailable")
        assert "store" not in response.text
    assert shop.events("request_handled") == []
    assert points(shop.reader, "http.server.requests") == []
    assert not shop.finished_spans()
    [line] = shop.events("not_ready")
    assert line["fields"] == {"dependency": "store", "error_type": "OSError"}


def test_start_and_stop_are_logged_with_the_configuration(shop: ShopTest) -> None:
    with small_service(shop):
        pass
    [started] = shop.events("service_started")
    assert len(started["fields"]["config_digest"]) == 12
    assert len(shop.events("service_stopped")) == 1
    assert all(json.loads(line)["version"] for line in shop.log.getvalue().splitlines())


def test_a_background_task_that_ends_stops_the_service(shop: ShopTest) -> None:
    """Otherwise a consumer could die while its process still looks healthy."""
    runtime = Runtime("cart", ServiceSettings(), shop.parts)
    stopped: list[bool] = []
    runtime.stop_process = lambda: stopped.append(True)

    async def broken() -> None:
        raise RuntimeError("hunter2")

    runtime.background(broken)
    with ServiceClient(runtime.app(APIRouter())) as client:
        client.get("/live")
        client.get("/live")
    assert stopped == [True]
    [line] = shop.events("background_task_ended")
    assert line["fields"] == {"error_type": "RuntimeError"}
