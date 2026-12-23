"""The HTTP connection to a provider: one fixed address, and recordings for tests.

SEC-17: the address is fixed in code. Proxies, redirects and every address from the
environment are ignored, and each request is checked once more just before it leaves.
"""

import hashlib
import json
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2
from pydantic import JsonValue

from nightshift_core.model import Sha256, StrictModel

MAX_BYTES = 5_000_000  # Of one answer. Real ones are far smaller.
KEPT_HEADERS = ("content-type", "retry-after")


class WireError(Exception):
    """Our own code refused the exchange. Trying again wouldn't help."""


def http_client(
    host: str, transport: httpx2.BaseTransport | None = None
) -> httpx2.Client:
    """`transport` replaces the network, for recordings and tests."""
    inner = transport or httpx2.HTTPTransport(trust_env=False, retries=0)
    return httpx2.Client(
        transport=FixedHost(host, inner), trust_env=False, follow_redirects=False
    )


class FixedHost(httpx2.BaseTransport):
    def __init__(self, host: str, inner: httpx2.BaseTransport) -> None:
        self._host = host
        self._inner = inner

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        there = url.scheme == "https" and url.host == self._host
        if not there or url.port not in (None, 443) or not self._named_in(request):
            raise WireError("a request to another address was refused")
        seconds = request.extensions.get("timeout", {}).get("read")
        response = self._inner.handle_request(request)
        assert isinstance(response.stream, httpx2.SyncByteStream)  # noqa: S101
        response.stream = _Limited(response.stream, seconds)
        return response

    def _named_in(self, request: httpx2.Request) -> bool:
        return request.headers.get("host") == self._host

    def close(self) -> None:
        self._inner.close()


class _Limited(httpx2.SyncByteStream):
    """httpx2 limits the wait for each piece. This limits the whole answer."""

    def __init__(self, inner: httpx2.SyncByteStream, seconds: float | None) -> None:
        self._inner = inner
        self._end = None if seconds is None else time.monotonic() + seconds

    def __iter__(self) -> Iterator[bytes]:
        size = 0
        for piece in self._inner:
            size += len(piece)
            if size > MAX_BYTES:
                raise WireError("the answer is too long")
            if self._end is not None and time.monotonic() > self._end:
                raise httpx2.ReadTimeout("the answer took too long")
            yield piece

    def close(self) -> None:
        self._inner.close()


class Exchange(StrictModel):
    """One request and its answer. Request headers are never kept: one is the key."""

    url: str
    request_sha256: Sha256
    request: JsonValue
    status: int
    headers: dict[str, str]
    response: str


class Recorder(httpx2.BaseTransport):
    """Passes requests on and adds each exchange to a file."""

    def __init__(self, path: Path, inner: httpx2.BaseTransport, secret: str) -> None:
        self._path = path
        self._inner = inner
        self._secret = secret

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = self._inner.handle_request(request)
        body = response.read()
        exchange = Exchange(
            url=str(request.url),
            request_sha256=_digest(request),
            request=json.loads(request.content),
            status=response.status_code,
            headers={k: response.headers[k] for k in _kept(response)},
            response=body.decode("utf-8", "replace"),
        )
        line = exchange.model_dump_json()
        if self._secret in line:
            raise WireError("the exchange holds the key, so it isn't recorded")
        with self._path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
        return _response(exchange)

    def close(self) -> None:
        self._inner.close()


class Replayer(httpx2.BaseTransport):
    """Gives recorded answers in order, and only to the same requests."""

    def __init__(self, path: Path) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        self._left = [Exchange.model_validate_json(line) for line in lines]

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if not self._left:
            raise WireError("the recording has no more answers")
        exchange = self._left.pop(0)
        same = exchange.request_sha256 == _digest(request)
        if not same or exchange.url != str(request.url):
            raise WireError("the request differs from the recorded one")
        return _response(exchange)


def _digest(request: httpx2.Request) -> str:
    """Hash the body without regard to spaces and the order of keys."""
    text = json.dumps(json.loads(request.content), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _kept(response: httpx2.Response) -> list[str]:
    return [name for name in KEPT_HEADERS if name in response.headers]


def _response(exchange: Exchange) -> httpx2.Response:
    return httpx2.Response(
        exchange.status, headers=exchange.headers, text=exchange.response
    )
