"""Calls to other services, with a time limit on every attempt."""

import asyncio
import time
from collections.abc import Mapping
from urllib.parse import quote

import httpx
from opentelemetry.metrics import Histogram
from pydantic import BaseModel, ValidationError

from nightshift_shop.errors import ErrorBody, ErrorCode
from nightshift_shop.logs import ShopLog, current_request_id
from nightshift_shop.retry import backoff

REQUEST_ID_HEADER = "X-Request-ID"
# Sending one of these twice has the same effect as sending it once (RFC 9110, 9.2.2).
# Any other method is sent once, because the first attempt may have worked.
REPEATABLE = frozenset({"GET", "HEAD", "PUT", "DELETE"})
RETRY_STATUSES = frozenset({502, 503, 504})
RETRY_BASE_S = 0.05
RETRY_CAP_S = 0.5


class UpstreamError(Exception):
    """The other service gave no usable answer. The call may still have worked."""

    def __init__(self, server: str, *, timed_out: bool = False) -> None:
        super().__init__(server)
        self.server = server
        self.timed_out = timed_out


class Rejected(Exception):
    """The other service understood the request and refused it."""

    def __init__(self, status: int, code: ErrorCode, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


class Upstream:
    def __init__(
        self,
        server: str,
        client: httpx.AsyncClient,
        timeout: float,
        attempts: int,
        log: ShopLog,
        duration: Histogram,
    ) -> None:
        self.server = server
        self.client = client
        self.timeout = timeout
        self.attempts = attempts
        self.log = log
        self.duration = duration

    async def call[T: BaseModel](
        self,
        method: str,
        route: str,
        answer: type[T] | None,
        *,
        path: Mapping[str, str] | None = None,
        query: Mapping[str, str | int] | None = None,
        body: BaseModel | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> T | None:
        """Send a request and check the answer. `route` is a template, for metrics."""
        response = await self._send(
            method,
            route,
            self.client.build_request(
                method,
                route.format_map(
                    {k: quote(v, safe="") for k, v in (path or {}).items()}
                ),
                params=query,
                content=body.model_dump_json() if body else None,
                headers={
                    **({"Content-Type": "application/json"} if body else {}),
                    REQUEST_ID_HEADER: current_request_id.get() or "",
                    **(headers or {}),
                },
            ),
        )
        try:
            if response.is_success:
                if answer is None or response.status_code == 204:
                    return None
                return answer.model_validate_json(response.content)
            if response.is_client_error:
                error = ErrorBody.model_validate_json(response.content)
                raise Rejected(response.status_code, error.code, error.message)
        except ValidationError:
            pass  # Handled below, like any other answer that makes no sense.
        self._failed(route, "UnexpectedAnswer", response.status_code)
        raise UpstreamError(self.server)

    async def get[T: BaseModel](
        self,
        route: str,
        answer: type[T],
        *,
        path: Mapping[str, str] | None = None,
        query: Mapping[str, str | int] | None = None,
    ) -> T:
        return self.required(
            await self.call("GET", route, answer, path=path, query=query)
        )

    def required[T](self, value: T | None) -> T:
        """Refuse an empty answer where a body is needed."""
        if value is None:
            raise UpstreamError(self.server)
        return value

    async def _send(
        self, method: str, route: str, request: httpx.Request
    ) -> httpx.Response:
        attempts = self.attempts if method in REPEATABLE else 1
        for attempt in range(1, attempts + 1):
            timed_out = False
            status: int | None = None
            start = time.perf_counter()
            try:
                # httpx limits each step. This limits the whole attempt.
                async with asyncio.timeout(self.timeout):
                    response = await self.client.send(request)
                status = response.status_code
                if status not in RETRY_STATUSES:
                    self._measure(method, route, start, "ok")
                    return response
                problem = "BadStatus"
            except (TimeoutError, httpx.TimeoutException) as error:
                timed_out, problem = True, type(error).__name__
            except httpx.HTTPError as error:
                problem = type(error).__name__
            self._measure(method, route, start, "timeout" if timed_out else "error")
            if attempt == attempts:
                self._failed(route, problem, status)
                raise UpstreamError(self.server, timed_out=timed_out)
            await asyncio.sleep(backoff(attempt, RETRY_BASE_S, RETRY_CAP_S))
        raise AssertionError("unreachable")

    def _measure(self, method: str, route: str, start: float, result: str) -> None:
        self.duration.record(
            time.perf_counter() - start,
            {
                "server": self.server,
                "http.request.method": method,
                "http.route": route,
                "result": result,
            },
        )

    def _failed(self, route: str, problem: str, status: int | None) -> None:
        self.log.warning(
            "upstream_failed",
            "A call to another service failed.",
            dependency=self.server,
            route=route,
            error_type=problem,
            status=status,
        )
