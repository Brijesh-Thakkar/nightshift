"""Calls between shop services: time limits, retries and trace headers."""

import asyncio
import json
from collections.abc import Callable, Coroutine

import httpx
import pytest
from pydantic import BaseModel, ConfigDict
from shop_testing import ShopTest, points

from nightshift_shop.errors import ErrorCode
from nightshift_shop.logs import current_request_id
from nightshift_shop.runtime import Runtime
from nightshift_shop.settings import ServiceSettings
from nightshift_shop.upstream import Rejected, UpstreamError

SAFE = ["GET", "HEAD", "PUT", "DELETE"]
UNSAFE = ["POST", "PATCH"]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str


type Handler = Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]


def call(
    shop: ShopTest, handler: Handler, method: str = "GET", **settings: float
) -> Item | None:
    async def run() -> Item | None:
        shop.parts.transport = lambda: httpx.MockTransport(handler)
        runtime = Runtime("cart", ServiceSettings.model_validate(settings), shop.parts)
        upstream = runtime.upstream("catalog", "http://catalog", 0.2)
        try:
            return await upstream.call(
                method, "/items/{item_id}", Item, path={"item_id": "a/b"}
            )
        finally:
            await runtime.close()

    return asyncio.run(run())


class Script:
    """Answer with each given status in turn, and count the calls."""

    def __init__(self, *answers: int | type[Exception]) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, int):
            return httpx.Response(answer, json={"name": "ok"})
        raise answer("no")


def test_returns_a_checked_model(shop: ShopTest) -> None:
    script = Script(200)
    assert call(shop, script) == Item(name="ok")
    assert script.requests[0].url.raw_path == b"/items/a%2Fb"


@pytest.mark.parametrize("method", SAFE)
@pytest.mark.parametrize("problem", [502, 503, 504, httpx.ConnectError])
def test_a_safe_request_is_retried(
    shop: ShopTest, method: str, problem: int | type[Exception]
) -> None:
    script = Script(problem, problem, 200)
    assert call(shop, script, method) == Item(name="ok")
    assert len(script.requests) == 3


@pytest.mark.parametrize("method", SAFE)
def test_retries_are_limited(shop: ShopTest, method: str) -> None:
    script = Script(503)
    with pytest.raises(UpstreamError):
        call(shop, script, method, upstream_attempts=3)
    assert len(script.requests) == 3


@pytest.mark.parametrize("method", UNSAFE)
@pytest.mark.parametrize(
    "problem", [502, 503, 504, httpx.ConnectError, httpx.ReadTimeout]
)
def test_an_unsafe_request_is_sent_once(
    shop: ShopTest, method: str, problem: int | type[Exception]
) -> None:
    script = Script(problem)
    with pytest.raises(UpstreamError):
        call(shop, script, method)
    assert len(script.requests) == 1


def test_a_slow_answer_is_cut_off(shop: ShopTest) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200)

    with pytest.raises(UpstreamError) as caught:
        call(shop, slow, upstream_attempts=1)
    assert caught.value.timed_out is True
    [line] = shop.events("upstream_failed")
    assert line["fields"]["dependency"] == "catalog"
    assert line["fields"]["route"] == "/items/{item_id}"


def test_waits_are_random_and_grow(
    shop: ShopTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: list[float] = []

    def full_wait(low: float, high: float) -> float:
        limits.append(high)
        return 0.0

    monkeypatch.setattr("nightshift_shop.retry.RANDOM.uniform", full_wait)
    with pytest.raises(UpstreamError):
        call(shop, Script(503), upstream_attempts=4)
    assert limits == [0.05, 0.1, 0.2]


def test_a_refusal_is_not_retried(shop: ShopTest) -> None:
    async def refuse(request: httpx.Request) -> httpx.Response:
        body = {"code": "out_of_stock", "message": "Gone.", "request_id": "r"}
        return httpx.Response(409, json=body)

    with pytest.raises(Rejected) as caught:
        call(shop, refuse)
    assert (caught.value.status, caught.value.code) == (409, ErrorCode.OUT_OF_STOCK)


@pytest.mark.parametrize(
    ("status", "content"),
    [(200, b"not json"), (200, b'{"name": 1}'), (302, b""), (404, b"<html>")],
)
def test_an_unexpected_answer_is_a_failure(
    shop: ShopTest, status: int, content: bytes
) -> None:
    async def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=content)

    with pytest.raises(UpstreamError):
        call(shop, odd)


def test_passes_on_the_trace_and_the_request_id(shop: ShopTest) -> None:
    script = Script(200)
    token = current_request_id.set("ab" * 16)
    try:
        call(shop, script)
    finally:
        current_request_id.reset(token)
    [request] = script.requests
    [span] = shop.finished_spans()
    assert span.context is not None
    assert request.headers["x-request-id"] == "ab" * 16
    assert f"{span.context.trace_id:032x}" in request.headers["traceparent"]


def test_each_attempt_is_measured_by_route_template(shop: ShopTest) -> None:
    call(shop, Script(503, 200))
    found = points(shop.reader, "http.client.request.duration")
    results = {labels["result"]: labels for labels, _ in found}
    assert set(results) == {"ok", "error"}
    assert results["ok"]["http.route"] == "/items/{item_id}"
    assert results["ok"]["server"] == "catalog"
    assert "a/b" not in json.dumps([labels for labels, _ in found])
