"""Request IDs, size limits, errors, metrics and one log line for every request."""

import asyncio
import re
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from opentelemetry import trace
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nightshift_shop.errors import ErrorCode, ServiceError, error_response, unavailable
from nightshift_shop.logs import current_request_id
from nightshift_shop.upstream import REQUEST_ID_HEADER, Rejected, UpstreamError

if TYPE_CHECKING:
    from nightshift_shop.runtime import Runtime

HEALTH_PATHS = frozenset({"/live", "/ready"})
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
BODY_TIMEOUT_S = 5.0
# A client could use these to join its request to any trace.
TRACE_HEADERS = frozenset({b"traceparent", b"tracestate", b"baggage"})

HTTP_ERRORS = {
    404: (ErrorCode.NOT_FOUND, "Not found."),
    405: (ErrorCode.METHOD_NOT_ALLOWED, "Method not allowed."),
}


def is_health_check(scope: Scope) -> bool:
    return scope["type"] == "http" and scope["path"] in HEALTH_PATHS


class TracingMiddleware:
    """Trace each request, except health checks."""

    def __init__(self, app: ASGIApp, runtime: Runtime) -> None:
        self.app = app
        self.traced = runtime.telemetry.instrument_app(app)
        self.public = runtime.public

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_health_check(scope):
            await self.app(scope, receive, send)
            return
        if self.public:
            kept = [item for item in scope["headers"] if item[0] not in TRACE_HEADERS]
            scope = {**scope, "headers": kept}
        await self.traced(scope, receive, send)


class RequestMiddleware:
    def __init__(self, app: ASGIApp, runtime: Runtime) -> None:
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = self.request_id(scope)
        status = 500
        started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                status, started = message["status"], True
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
                # The span ends with the response, so later would be too late.
                name_span(scope)
            await send(message)

        token = current_request_id.set(request_id)
        start = time.perf_counter()
        try:
            body = await self.read_body(scope, receive)
            await self.app(scope, replay(body, receive), send_with_id)
        except ServiceError as error:
            response = error_response(
                error.status, error.code, error.message, request_id
            )
            await response(scope, receive, send_with_id)
        except Exception as error:
            self.runtime.log.error(
                "unhandled_error",
                "A request failed with an unexpected error.",
                error_type=type(error).__name__,
            )
            if not started:
                response = error_response(
                    500, ErrorCode.INTERNAL_ERROR, "Internal error.", request_id
                )
                await response(scope, receive, send_with_id)
        finally:
            if not is_health_check(scope):
                self.record(scope, status, time.perf_counter() - start)
            current_request_id.reset(token)

    def request_id(self, scope: Scope) -> str:
        given = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
        if not self.runtime.public and REQUEST_ID.fullmatch(given):
            return given
        return uuid4().hex

    async def read_body(self, scope: Scope, receive: Receive) -> bytes:
        """Read the whole body, which is small, so its size can be checked first."""
        limit = self.runtime.settings.max_body_bytes
        too_large = ServiceError(
            413, ErrorCode.TOO_LARGE, "The request body is too large."
        )
        length = Headers(scope=scope).get("content-length", "0")
        if length.isdecimal() and int(length[:20]) > limit:
            raise too_large
        body = bytearray()
        try:
            async with asyncio.timeout(BODY_TIMEOUT_S):
                while True:
                    message = await receive()
                    body += message.get("body", b"")
                    if len(body) > limit:
                        raise too_large
                    if not message.get("more_body", False):
                        return bytes(body)
        except TimeoutError:
            raise ServiceError(
                408, ErrorCode.TOO_SLOW, "The request took too long to arrive."
            ) from None

    def record(self, scope: Scope, status: int, seconds: float) -> None:
        method, route = method_and_route(scope)
        labels: dict[str, str | int] = {
            "http.request.method": method,
            "http.route": route,
            "http.response.status_code": status,
        }
        metrics = self.runtime.metrics
        metrics.requests.add(1, labels)
        metrics.request_duration.record(seconds, labels)
        if status >= 500:
            metrics.errors.add(1, labels)
        self.write_line(scope, method, route, status, round(seconds * 1000, 1))

    def write_line(
        self, scope: Scope, method: str, route: str, status: int, duration: float
    ) -> None:
        if self.runtime.public:
            self.runtime.log.info(
                "request_handled",
                "Request handled.",
                method=method,
                route=route,
                status=status,
                duration_ms=duration,
                user_agent=Headers(scope=scope).get("user-agent"),
            )
        else:
            self.runtime.log.info(
                "request_handled",
                "Request handled.",
                method=method,
                route=route,
                status=status,
                duration_ms=duration,
            )


def method_and_route(scope: Scope) -> tuple[str, str]:
    """Return fixed words only, never the method or path that a client made up."""
    method = scope["method"] if scope["method"] in METHODS else "OTHER"
    return method, getattr(scope.get("route"), "path", "unmatched")


def name_span(scope: Scope) -> None:
    if is_health_check(scope):
        return
    method, route = method_and_route(scope)
    span = trace.get_current_span()
    span.update_name(f"{method} {route}")
    span.set_attribute("http.route", route)


def replay(body: bytes, receive: Receive) -> Receive:
    """Hand over a body that was already read, then wait for the client as usual."""
    sent = False

    async def receive_again() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive_again


def install_error_handlers(app: FastAPI, *, public: bool) -> None:
    def respond(status: int, code: ErrorCode, message: str) -> JSONResponse:
        return error_response(
            status, code, message, current_request_id.get() or "unknown"
        )

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, error: ServiceError) -> JSONResponse:
        return respond(error.status, error.code, error.message)

    @app.exception_handler(UpstreamError)
    async def upstream_error(request: Request, error: UpstreamError) -> JSONResponse:
        if error.timed_out:
            return respond(504, ErrorCode.TIMEOUT, "The service took too long.")
        problem = unavailable()
        return respond(problem.status, problem.code, problem.message)

    @app.exception_handler(Rejected)
    async def rejected(request: Request, error: Rejected) -> JSONResponse:
        # The public service passes a refusal on. Elsewhere, a refusal that the code
        # didn't expect means that two services disagree.
        if public:
            return respond(error.status, error.code, error.message)
        return respond(500, ErrorCode.INTERNAL_ERROR, "Internal error.")

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # The details would repeat what the client sent.
        return respond(422, ErrorCode.INVALID_REQUEST, "Invalid request.")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        code, message = HTTP_ERRORS.get(
            error.status_code, (ErrorCode.INVALID_REQUEST, "Invalid request.")
        )
        return respond(error.status_code, code, message)
