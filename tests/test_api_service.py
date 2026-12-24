"""API behaviour through ASGI, with a real database and with none."""

import asyncio
import io
import json
import logging
from collections.abc import Iterator

import httpx
import pytest
from deploy import newest_migration
from fastapi import FastAPI
from signed_client import EdgeSigner
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from nightshift_api.app import create_app
from nightshift_api.db import Database
from nightshift_api.policy import Policy, access
from nightshift_api.settings import Settings
from nightshift_runs.logs import JsonFormatter

HEAD_REVISION = newest_migration()
EDGE = EdgeSigner(bytes.fromhex("ab" * 32))
SECRET = "do-not-print-me"  # noqa: S105  (a marker the tests search for)


def get(app: FastAPI, path: str, method: str = "GET", **headers: str) -> httpx.Response:
    async def call() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=transport, base_url="http://test", auth=EDGE
            ) as client,
        ):
            return await client.request(method, path, headers=headers)

    return asyncio.run(call())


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


def lines(log: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in log.getvalue().splitlines()]


def assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"code", "message", "request_id"}
    assert body["code"] == code
    assert body["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize("path", ["/healthz", "/health"])
def test_health_ignores_the_database(offline_settings: Settings, path: str) -> None:
    response = get(create_app(offline_settings), path)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_when_the_database_is_up(api_settings: Settings) -> None:
    response = get(create_app(api_settings), "/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_when_the_database_is_down(offline_settings: Settings) -> None:
    response = get(create_app(offline_settings), "/readyz")
    assert_error(response, 503, "unavailable")


def test_status_reads_the_real_revision(api_settings: Settings) -> None:
    response = get(create_app(api_settings), "/api/v1/status")
    assert response.status_code == 200
    assert response.json() == {
        "service": "nightshift-api",
        "version": "0.0.0",
        "commit": "dev",
        "database": "ok",
        "schema_revision": HEAD_REVISION,
    }


def test_status_shows_the_commit(offline_settings: Settings) -> None:
    settings = offline_settings.model_copy(update={"git_commit": "abcdef0"})
    response = get(create_app(settings), "/api/v1/status")
    assert response.json()["commit"] == "abcdef0"


def test_status_hides_why_the_database_is_down(
    offline_settings: Settings, log: io.StringIO
) -> None:
    response = get(create_app(offline_settings), "/api/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert (body["database"], body["schema_revision"]) == ("unavailable", None)
    warning = lines(log)[0]
    assert warning["event"] == "database unavailable"
    assert warning["request_id"] == response.headers["X-Request-ID"]
    for output in (response.text, log.getvalue()):
        for word in ("offline-host", "offline-user", "offline-db", "psycopg", SECRET):
            assert word not in output


def failing_app(settings: Settings) -> FastAPI:
    async def fail() -> None:
        raise RuntimeError(SECRET)

    app = create_app(settings)
    app.add_api_route("/fail/{item}", fail, dependencies=[access(Policy.PUBLIC)])
    return app


def test_unhandled_exception_is_safe(
    offline_settings: Settings, log: io.StringIO
) -> None:
    response = get(failing_app(offline_settings), "/fail/one")
    assert_error(response, 500, "internal_error")
    assert SECRET not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text
    records = lines(log)
    request_id = response.json()["request_id"]
    assert {record["request_id"] for record in records} == {request_id}
    assert any(record.get("error_type") == "RuntimeError" for record in records)
    assert SECRET not in log.getvalue()


def test_request_log_has_only_safe_fields(
    offline_settings: Settings, log: io.StringIO
) -> None:
    app = failing_app(offline_settings)
    response = get(app, f"/fail/{SECRET}?q={SECRET}", Authorization=SECRET)
    record = lines(log)[-1]
    assert set(record) == {
        "time", "level", "logger", "event",
        "request_id", "method", "route", "status", "duration_ms",
    }  # fmt: skip
    assert record["event"] == "request"
    assert record["request_id"] == response.headers["X-Request-ID"]
    assert (record["method"], record["route"], record["status"]) == (
        "GET", "/fail/{item}", 500,
    )  # fmt: skip
    assert SECRET not in log.getvalue()


def test_messages_from_libraries_cannot_leak(log: io.StringIO) -> None:
    logger = logging.getLogger("nightshift_api.library")
    error = RuntimeError(SECRET)
    logger.warning("connecting to %s", SECRET)
    logger.error(error)
    logger.error(f"Traceback (most recent call last):\n  RuntimeError: {SECRET}")
    logger.error("failed", exc_info=error)
    assert [record["event"] for record in lines(log)] == [
        "connecting to %s",
        "RuntimeError",
        "Traceback (most recent call last):",
        "failed",
    ]
    assert SECRET not in log.getvalue()


def test_unmatched_paths_are_not_logged(
    offline_settings: Settings, log: io.StringIO
) -> None:
    get(create_app(offline_settings), f"/{SECRET}")
    assert lines(log)[-1]["route"] == "unmatched"
    assert SECRET not in log.getvalue()


@pytest.mark.parametrize("path", ["/healthz", "/health", "/readyz", "/api/v1/status"])
def test_unknown_query_parameters_are_rejected(
    api_settings: Settings, path: str
) -> None:
    response = get(create_app(api_settings), f"{path}?{SECRET}=1")
    assert_error(response, 422, "invalid_request")
    assert SECRET not in response.text


def test_client_request_id_is_ignored(offline_settings: Settings) -> None:
    response = get(
        create_app(offline_settings), "/healthz", **{"X-Request-ID": "chosen-by-client"}
    )
    assert len(response.headers.get_list("X-Request-ID")) == 1
    assert len(response.headers["X-Request-ID"]) == 32
    assert "chosen-by-client" not in str(response.headers)


@pytest.mark.parametrize(
    "path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect", "/healthz/"]
)
def test_hidden_and_unknown_paths(offline_settings: Settings, path: str) -> None:
    assert_error(get(create_app(offline_settings), path), 404, "not_found")


def test_wrong_method(offline_settings: Settings) -> None:
    response = get(create_app(offline_settings), "/healthz", "POST")
    assert_error(response, 405, "method_not_allowed")


def test_transactions_have_a_local_timeout(api_settings: Settings) -> None:
    async def check() -> None:
        database = Database(api_settings.database_url)
        try:
            async with database.transaction() as connection:
                shown = await connection.scalar(text("SHOW statement_timeout"))
                assert shown == "2s"
                raw = await connection.get_raw_connection()
                assert raw.driver_connection is not None
                assert raw.driver_connection.prepare_threshold is None
            async with database.engine.connect() as connection:
                shown = await connection.scalar(text("SHOW statement_timeout"))
                assert shown == "0"
            with pytest.raises(DBAPIError):
                async with database.transaction() as connection:
                    await connection.execute(text("SELECT pg_sleep(5)"))
        finally:
            await database.dispose()

    asyncio.run(check())
