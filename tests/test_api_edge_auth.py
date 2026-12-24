"""The API refuses every request that the edge did not sign (SEC-05).

These tests build signatures with their own code, so a mistake in the API's code
can't hide itself.
"""

import asyncio
import hashlib
import hmac
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.types import Message, Scope

from nightshift_api.app import create_app
from nightshift_api.db import Database
from nightshift_api.policy import Policy, access
from nightshift_api.settings import Settings
from nightshift_runs.logs import JsonFormatter

KEY, OLD_KEY, WRONG_KEY = "ab" * 32, "cd" * 32, "ef" * 32
STATUS = "/api/v1/status"
LIMIT = 64 * 1024
Headers = list[tuple[bytes, bytes]]


def sign(
    method: str = "GET",
    target: str = STATUS,
    body: bytes = b"",
    *,
    age: int = 0,
    key: str = KEY,
) -> Headers:
    timestamp = str(int(time.time()) - age)
    lines = ["v1", timestamp, method, target, hashlib.sha256(body).hexdigest()]
    message = "\n".join(lines).encode()
    signature = hmac.new(bytes.fromhex(key), message, hashlib.sha256).hexdigest()
    return [
        (b"x-edge-timestamp", timestamp.encode()),
        (b"x-edge-signature", signature.encode()),
    ]


@dataclass
class Answer:
    status: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    chunks_read: int = 0

    def safe_parts(self) -> tuple[object, ...]:
        """Everything a caller sees, without the ID that differs each time."""
        body = json.loads(self.body)
        request_id = body.pop("request_id")
        headers = {name: v for name, v in self.headers.items() if v != request_id}
        assert self.headers["x-request-id"] == request_id
        return self.status, headers, body


def send(
    app: FastAPI,
    method: str,
    target: str,
    headers: Headers,
    chunks: tuple[bytes, ...] = (b"",),
) -> Answer:
    """Call the app as a server would, with full control over the raw request."""
    raw_path, _, query = target.encode().partition(b"?")
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        # A server gives both: the decoded path and the bytes from the wire.
        "path": raw_path.replace(b"%2F", b"/").decode(),
        "raw_path": raw_path,
        "query_string": query,
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
    }
    answer, rest = Answer(), list(chunks)

    async def receive() -> Message:
        if not rest:
            return {"type": "http.disconnect"}
        answer.chunks_read += 1
        return {"type": "http.request", "body": rest.pop(0), "more_body": bool(rest)}

    async def reply(message: Message) -> None:
        if message["type"] == "http.response.start":
            answer.status = message["status"]
            answer.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        else:
            answer.body += message.get("body", b"")

    asyncio.run(app(scope, receive, reply))
    return answer


class CountingDatabase(Database):
    """Counts how often anything tries to use the database."""

    calls = 0

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        self.calls += 1
        async with super().transaction() as connection:
            yield connection


async def echo(request: Request) -> dict[str, object]:
    return {"size": len(body := await request.body()), "end": body[-3:].decode()}


async def show(name: str) -> dict[str, str]:
    return {"name": name}


@pytest.fixture
def database(offline_settings: Settings) -> CountingDatabase:
    return CountingDatabase(offline_settings.database_url)


@pytest.fixture
def app(offline_settings: Settings, database: CountingDatabase) -> FastAPI:
    return build(offline_settings, database)


def build(settings: Settings, database: Database) -> FastAPI:
    app = create_app(settings)
    app.state.database = database
    public = [access(Policy.PUBLIC)]
    app.add_api_route("/echo", echo, methods=["POST"], dependencies=public)
    app.add_api_route("/files/{name:path}", show, dependencies=public)
    return app


@pytest.fixture
def log() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nightshift_api")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield stream
    logger.removeHandler(handler)
    logger.setLevel(level)


def reasons(log: io.StringIO) -> list[object]:
    records = [json.loads(line) for line in log.getvalue().splitlines()]
    return [record["reason"] for record in records if "reason" in record]


def test_accepts_a_signed_request(app: FastAPI, database: CountingDatabase) -> None:
    assert send(app, "GET", STATUS, sign()).status == 200
    assert database.calls == 1


def test_only_the_health_routes_need_no_signature(app: FastAPI) -> None:
    assert send(app, "GET", "/healthz", []).status == 200
    assert send(app, "GET", "/health", []).status == 200
    for target in (
        "/readyz",
        "/",
        "/healthz/",
        "/health/",
        "/healt",
        "/%68ealthz",
        "/healthz%2F",
    ):
        assert send(app, "GET", target, []).status == 401, target


TIMESTAMP, SIGNATURE = b"x-edge-timestamp", b"x-edge-signature"


def changed(name: bytes, value: bytes) -> Headers:
    return [(key, value if key == name else old) for key, old in sign()]


def refused() -> dict[str, tuple[str, str, Headers, str]]:
    """Name each request, with the reason that only the log may show.

    Built for each test, because a signature is valid for only 60 seconds.
    """
    return {
        "unsigned": ("GET", STATUS, [], "missing_header"),
        "no timestamp": ("GET", STATUS, sign()[1:], "missing_header"),
        "no signature": ("GET", STATUS, sign()[:1], "missing_header"),
        "two timestamps": ("GET", STATUS, sign()[:1] + sign(), "duplicate_header"),
        "two signatures": ("GET", STATUS, sign() + sign()[1:], "duplicate_header"),
        "wrong signature": (
            "GET", STATUS, changed(SIGNATURE, b"0" * 64), "wrong_signature",
        ),
        "short signature": (
            "GET", STATUS, changed(SIGNATURE, b"0" * 63), "malformed_header",
        ),
        "upper-case signature": (
            "GET", STATUS, changed(SIGNATURE, b"A" * 64), "malformed_header",
        ),
        "signature is not ASCII": (
            "GET", STATUS, changed(SIGNATURE, b"\xe9" * 64), "malformed_header",
        ),
        "timestamp is not a number": (
            "GET", STATUS, changed(TIMESTAMP, b"now"), "malformed_header",
        ),
        "timestamp has a sign": (
            "GET", STATUS, changed(TIMESTAMP, b"+1766361600"), "malformed_header",
        ),
        "timestamp has a line break": (
            "GET", STATUS, changed(TIMESTAMP, b"1766361600\n"), "malformed_header",
        ),
        "timestamp is huge": (
            "GET", STATUS, changed(TIMESTAMP, b"9" * 5000), "malformed_header",
        ),
        "wrong key": ("GET", STATUS, sign(key=WRONG_KEY), "wrong_signature"),
        "old key without a rotation": (
            "GET", STATUS, sign(key=OLD_KEY), "wrong_signature",
        ),
        "changed method": ("POST", STATUS, sign(), "wrong_signature"),
        "changed path": ("GET", "/readyz", sign(), "wrong_signature"),
        "added query": ("GET", f"{STATUS}?a=1", sign(), "wrong_signature"),
        "changed query": (
            "GET", f"{STATUS}?a=2", sign(target=f"{STATUS}?a=1"), "wrong_signature",
        ),
        "reordered query": (
            "GET", f"{STATUS}?b=2&a=1", sign(target=f"{STATUS}?a=1&b=2"),
            "wrong_signature",
        ),
        "signed the decoded path": (
            "GET", "/files/a%2Fb", sign(target="/files/a/b"), "wrong_signature",
        ),
        "signed the encoded path": (
            "GET", "/files/a/b", sign(target="/files/a%2Fb"), "wrong_signature",
        ),
        "unknown path": ("GET", "/no/such/path", [], "missing_header"),
    }  # fmt: skip


@pytest.mark.parametrize("case", list(refused()))
def test_refuses(
    app: FastAPI, database: CountingDatabase, log: io.StringIO, case: str
) -> None:
    method, target, headers, reason = refused()[case]
    answer = send(app, method, target, headers)
    assert reasons(log) == [reason]
    assert database.calls == 0
    # Every refusal looks the same to the caller.
    assert answer.safe_parts() == send(app, "GET", STATUS, []).safe_parts()
    assert answer.status == 401
    assert json.loads(answer.body)["code"] == "unauthorized"
    assert reason not in answer.body.decode()


@pytest.mark.parametrize(
    ("age", "status", "expected"),
    [
        (58, 200, []),
        (-59, 200, []),
        (61, 401, ["expired"]),
        (3600, 401, ["expired"]),
        (-62, 401, ["from_the_future"]),
        (-3600, 401, ["from_the_future"]),
    ],
)
def test_the_window_is_60_seconds_both_ways(
    app: FastAPI,
    database: CountingDatabase,
    log: io.StringIO,
    age: int,
    status: int,
    expected: list[str],
) -> None:
    assert send(app, "GET", STATUS, sign(age=age)).status == status
    assert reasons(log) == expected
    assert database.calls == (1 if status == 200 else 0)


def test_accepts_the_previous_key_during_a_rotation(
    offline_settings: Settings, database: CountingDatabase
) -> None:
    rotating = offline_settings.model_copy(
        update={"edge_hmac_previous_key": SecretStr(OLD_KEY)}
    )
    app = build(rotating, database)
    assert send(app, "GET", STATUS, sign()).status == 200
    assert send(app, "GET", STATUS, sign(key=OLD_KEY)).status == 200
    assert send(app, "GET", STATUS, sign(key=WRONG_KEY)).status == 401


def test_uses_the_raw_path_and_query(app: FastAPI) -> None:
    target = "/files/a%2Fb?x=%26&y=+"
    answer = send(app, "GET", target, sign(target=target))
    assert (answer.status, answer.body) == (200, b'{"name":"a/b"}')


def test_the_route_still_gets_the_whole_body(app: FastAPI) -> None:
    body = b"x" * (LIMIT - 3) + b"end"
    headers = sign("POST", "/echo", body)
    answer = send(app, "POST", "/echo", headers, (body[:9], b"", body[9:]))
    assert json.loads(answer.body) == {"size": LIMIT, "end": "end"}


def test_refuses_a_changed_body(app: FastAPI, log: io.StringIO) -> None:
    headers = sign("POST", "/echo", b"one")
    assert send(app, "POST", "/echo", headers, (b"two",)).status == 401
    assert reasons(log) == ["wrong_signature"]


@pytest.mark.parametrize("declared", [None, b"1", b"9999999"])
def test_refuses_a_large_body_without_reading_it_all(
    app: FastAPI, log: io.StringIO, declared: bytes | None
) -> None:
    chunk = b"x" * LIMIT
    headers = sign("POST", "/echo", chunk * 5)
    if declared is not None:
        headers.append((b"content-length", declared))
    answer = send(app, "POST", "/echo", headers, (chunk,) * 5)
    assert answer.status == 401
    assert answer.chunks_read <= 2
    assert reasons(log) == ["body_too_large"]


def test_refuses_an_upload_that_stops_early(app: FastAPI, log: io.StringIO) -> None:
    assert send(app, "POST", "/echo", sign("POST", "/echo"), ()).status == 401
    assert reasons(log) == ["body_incomplete"]


def test_does_not_read_the_body_of_an_unsigned_request(app: FastAPI) -> None:
    answer = send(app, "POST", "/echo", [], (b"x",) * 5)
    assert (answer.status, answer.chunks_read) == (401, 0)


def test_the_log_never_shows_the_signature_or_key(
    app: FastAPI, log: io.StringIO
) -> None:
    for headers in (sign(), sign(key=WRONG_KEY)):
        send(app, "GET", STATUS, headers)
        assert headers[1][1].decode() not in log.getvalue()
    assert KEY not in log.getvalue()
