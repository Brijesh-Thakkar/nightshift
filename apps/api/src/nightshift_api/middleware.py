"""Give each request an ID, log it once, and hide unhandled errors."""

import logging
import time
import traceback
from uuid import uuid4

from fastapi.routing import iter_route_contexts
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nightshift_api.errors import ErrorCode, error_response
from nightshift_runs.logs import current_request_id, current_run_id

logger = logging.getLogger("nightshift_api")

HEADER = "X-Request-ID"


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Always a new ID. One sent by the client could forge or confuse log entries.
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        status: int | None = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[HEADER] = request_id
            await send(message)

        token = current_request_id.set(request_id)
        run_token = current_run_id.set(None)  # A route may set it.
        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_id)
        except Exception as error:
            # Not logger.exception(): a traceback could contain secrets.
            logger.error(
                "unhandled exception",
                extra={
                    "error_type": type(error).__name__,
                    "error_at": location(error),
                },
            )
            if status is None:
                response = error_response(
                    500, ErrorCode.INTERNAL_ERROR, "Internal error.", request_id
                )
                await response(scope, receive, send_with_id)
        finally:
            logger.info(
                "request",
                extra={
                    "method": scope["method"],
                    "route": route_template(scope),
                    "status": status,
                    "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                },
            )
            current_run_id.reset(run_token)
            current_request_id.reset(token)


def location(error: Exception) -> str:
    """Name the file, line and function that raised, without source or message."""
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return "unknown"
    return f"{frames[-1].filename}:{frames[-1].lineno} {frames[-1].name}"


def route_template(scope: Scope) -> str:
    """Return a path such as /runs/{id}, never the path that was requested."""
    route = scope.get("route")
    for context in iter_route_contexts(scope["app"].routes):
        if route is not None and context.original_route is route:
            return context.path or "unknown"
    return "unmatched"
