"""Sign httpx requests as the edge Worker does. Only for tests."""

import time
from collections.abc import Generator

import httpx

from nightshift_api.edge_signature import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign


class EdgeSigner(httpx.Auth):
    requires_request_body = True

    def __init__(self, key: bytes) -> None:
        self.key = key

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response]:
        timestamp = str(int(time.time())).encode()
        signature = sign(
            self.key, timestamp, request.method, request.url.raw_path, request.content
        )
        request.headers[TIMESTAMP_HEADER.decode()] = timestamp.decode()
        request.headers[SIGNATURE_HEADER.decode()] = signature
        yield request
