"""Schemathesis tries whatever the public API might not expect (PRD section 10.1).

It checks each answer against openapi.json. On top of that, no answer may hold a label,
a stack trace or an internal name.
"""

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import schemathesis
from api_runs import FakeQueue, start, wish
from conftest import api_settings_for
from hypothesis import HealthCheck
from hypothesis import settings as hypothesis_settings
from local_postgres import LocalPostgres
from run_rows import INCIDENT, MARKER, add_incident, clear_runs, connect, set_switch
from schemathesis import Case
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nightshift_api.app import create_app
from nightshift_api.edge_auth import read_body
from nightshift_api.edge_signature import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from nightshift_api.settings import Settings

SCHEMA = json.loads((Path(__file__).parents[1] / "apps/api/openapi.json").read_text())
# The edge lets only these through. The rest is for the platform.
SCHEMA["paths"] = {
    path: item for path, item in SCHEMA["paths"].items() if path.startswith("/api/")
}
KEY = bytes.fromhex("ab" * 32)
INTERNAL = re.compile(
    r"Traceback|nightshift_|\.py\b|psycopg|sqlalchemy|pydantic|SELECT |INSERT |"
    r"lease|idempotency_keys|rate_limits|postgres(ql)?://|googleapis|/home/",
    re.IGNORECASE,
)


class Edge:
    """Signs each request as the edge does, and replaces every valid run ID and
    incident ID by one that exists. Otherwise nearly every answer would be a 404."""

    def __init__(self, app: ASGIApp, run_id: str) -> None:
        self.app = app
        self.run_id = run_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["path"] == "/openapi.json":
            await JSONResponse(SCHEMA)(scope, receive, send)
            return
        body = re.sub(
            rb"inc_[a-z0-9]{4,32}", INCIDENT.encode(), await read_body(receive)
        )
        raw = re.sub(rb"run_[0-9a-f]{32}", self.run_id.encode(), scope["raw_path"])
        path = re.sub(r"run_[0-9a-f]{32}", self.run_id, scope["path"])
        target = raw + (b"?" + scope["query_string"] if scope["query_string"] else b"")
        now = str(int(time.time())).encode()
        names = (TIMESTAMP_HEADER, SIGNATURE_HEADER, b"content-length")
        headers = [
            *((name, value) for name, value in scope["headers"] if name not in names),
            (TIMESTAMP_HEADER, now),
            (SIGNATURE_HEADER, sign(KEY, now, scope["method"], target, body).encode()),
        ]

        async def signed() -> Message:
            return {"type": "http.request", "body": body, "more_body": False}

        changed = {**scope, "headers": headers, "raw_path": raw, "path": path}
        await self.app(changed, signed, send)


@pytest.fixture(scope="module")
def api(postgres: LocalPostgres, database: str) -> Iterator[ASGIApp]:
    add_incident(postgres, database)
    clear_runs(postgres, database)
    set_switch(postgres, database, on=True)
    settings: Settings = api_settings_for(postgres, database)
    app = create_app(settings, FakeQueue())
    run_id = start(app, wish())[0].json()["id"]
    event = {
        "kind": "tool_used", "tool": "query_metric", "evidence_id": "ev_001",
        "arguments": "{}", "is_error": False, "result": "{}",
    }  # fmt: skip
    with connect(postgres, "migrator", database) as owner:
        owner.execute("UPDATE runs SET state = 'running' WHERE id = %s", (run_id,))
        owner.execute(
            "INSERT INTO run_events (run_id, number, event) VALUES (%s, 1, %s)",
            (run_id, json.dumps(event)),
        )
    yield Edge(app, run_id)
    set_switch(postgres, database, on=False)


@pytest.fixture(scope="module")
def web_schema(api: ASGIApp) -> object:
    return schemathesis.openapi.from_asgi("/openapi.json", api)


schema = schemathesis.pytest.from_fixture("web_schema")


@schema.parametrize()
@hypothesis_settings(
    max_examples=60, deadline=None, suppress_health_check=list(HealthCheck)
)
def test_every_answer_fits_the_schema_and_leaks_nothing(case: Case[Any]) -> None:
    answer = case.call()
    assert answer.status_code < 500 or answer.status_code == 503, answer.text
    text = answer.text + json.dumps(dict(answer.headers), default=str)
    assert MARKER not in text
    assert not INTERNAL.search(text), text
    case.validate_response(answer)
