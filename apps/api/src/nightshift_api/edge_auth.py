"""Refuse every request that the edge did not sign, before any routing (SEC-05)."""

import logging
import time
from collections.abc import Sequence

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nightshift_api.edge_signature import (
    MAX_BODY_BYTES,
    Reason,
    RefusedError,
    check_signature,
    check_time,
    read_headers,
)
from nightshift_api.errors import ErrorCode, error_response

logger = logging.getLogger("nightshift_api")

# The platform and the deploy call these without a signature. /readyz is not here,
# because it wakes the database.
UNSIGNED_PATHS = frozenset({b"/healthz", b"/health"})


class EdgeAuthMiddleware:
    def __init__(self, app: ASGIApp, keys: Sequence[bytes]) -> None:
        if not keys:
            raise ValueError("at least one signing key is needed")
        self.app = app
        self.keys = keys

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            raise RuntimeError(f"unsupported connection type: {scope['type']}")
        if scope["raw_path"] in UNSIGNED_PATHS:
            await self.app(scope, receive, send)
            return
        try:
            body = await self.check(scope, receive)
        except RefusedError as error:
            logger.warning("request refused", extra={"reason": error.reason.value})
            response = error_response(
                401,
                ErrorCode.UNAUTHORIZED,
                "Unauthorized.",
                scope["state"]["request_id"],
            )
            await response(scope, receive, send)
            return
        await self.app(scope, replay(body, receive), send)

    async def check(self, scope: Scope, receive: Receive) -> bytes:
        """Return the body if the request is signed. The cheap checks come first."""
        timestamp, signature = read_headers(scope["headers"])
        check_time(timestamp, time.time())
        body = await read_body(receive)
        # The bytes from the wire. scope["path"] is decoded, so two different
        # targets could share it.
        target: bytes = scope["raw_path"]
        if scope["query_string"]:
            target += b"?" + scope["query_string"]
        check_signature(self.keys, signature, timestamp, scope["method"], target, body)
        return body


async def read_body(receive: Receive) -> bytes:
    """Read the body, stopping at the limit. Content-Length is not trusted."""
    body = bytearray()
    more = True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            raise RefusedError(Reason.BODY_INCOMPLETE)
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
            raise RefusedError(Reason.BODY_TOO_LARGE)
        more = message.get("more_body", False)
    return bytes(body)


def replay(body: bytes, receive: Receive) -> Receive:
    """Give the checked body to the app, then pass on what follows."""
    done = False

    async def receive_again() -> Message:
        nonlocal done
        if done:
            return await receive()
        done = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive_again
