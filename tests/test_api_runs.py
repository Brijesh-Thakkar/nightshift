"""The public endpoints for runs, on a real Postgres (PRD section 10.1)."""

import asyncio
import base64
import io
import json
import logging
from collections.abc import Iterator
from uuid import uuid4

import httpx2
import psycopg
import pytest
from api_runs import FakeQueue, codes, read, start, wish
from fastapi import FastAPI
from local_postgres import LocalPostgres
from run_rows import (
    INCIDENT,
    MARKER,
    add_incident,
    add_run,
    clear_runs,
    connect,
    set_switch,
)

from nightshift_api.app import create_app
from nightshift_api.settings import Settings, SettingsError, load_settings
from nightshift_api.task_queue import CloudTasks, QueueUnavailable
from nightshift_runs.logs import JsonFormatter

RESULT: dict[str, object] = {
    "diagnosis": None,
    "verification": "not checked",
    "reasons": [],
    "second_read": "not done",
    "spent": {
        "input_tokens": 1,
        "output_tokens": 1,
        "turns": 1,
        "tool_calls": 1,
        "seconds": 1.5,
        "cost_nano": 5,
    },
}


@pytest.fixture
def owner(
    postgres: LocalPostgres, database: str
) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    add_incident(postgres, database)
    clear_runs(postgres, database)
    set_switch(postgres, database, on=True)
    with connect(postgres, "migrator", database) as connection:
        yield connection
    set_switch(postgres, database, on=False)


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def app(
    api_settings: Settings,
    queue: FakeQueue,
    owner: psycopg.Connection[tuple[object, ...]],
) -> FastAPI:
    return create_app(api_settings, queue)


def finish(owner: psycopg.Connection[tuple[object, ...]], run_id: str) -> None:
    for state in ("running", "verifying"):
        owner.execute("UPDATE runs SET state = %s WHERE id = %s", (state, run_id))
    owner.execute("INSERT INTO diagnoses VALUES (%s, %s)", (run_id, json.dumps(RESULT)))
    owner.execute(
        "UPDATE runs SET state = 'completed', finished_at = now() WHERE id = %s",
        (run_id,),
    )


def test_incidents_have_no_label(app: FastAPI) -> None:
    [answer] = read(app, "/api/v1/incidents")
    assert answer.status_code == 200
    body = answer.json()
    assert body["live"] == "open"
    assert "synthetic" in body["notice"]
    [incident] = [item for item in body["incidents"] if item["id"] == INCIDENT]
    assert set(incident) == {"id", "difficulty", "alert"}
    assert MARKER not in answer.text


def test_incidents_say_when_nothing_can_start(
    app: FastAPI,
    api_settings: Settings,
    postgres: LocalPostgres,
    database: str,
) -> None:
    assert (
        read(create_app(api_settings), "/api/v1/incidents")[0].json()["live"] == "off"
    )
    set_switch(postgres, database, on=False)
    assert read(app, "/api/v1/incidents")[0].json()["live"] == "off"
    assert codes(start(app, wish())) == ["runs_off"]
    assert codes(start(create_app(api_settings), wish())) == ["runs_off"]


def test_a_run_from_start_to_end(
    app: FastAPI,
    queue: FakeQueue,
    owner: psycopg.Connection[tuple[object, ...]],
) -> None:
    [started] = start(app, wish())
    assert started.status_code == 202
    run_id = started.json()["id"]
    assert queue.added == [run_id]
    path = f"/api/v1/runs/{run_id}"
    waiting = read(app, path)[0].json()
    assert waiting["state"] == "queued"
    assert waiting["result"] is waiting["answer"] is None
    finish(owner, run_id)
    done = read(app, path)[0].json()
    assert done["state"] == "completed"
    assert done["result"]["spent"]["seconds"] == 1.5
    assert MARKER in done["answer"]["faults"][0]["description"]


@pytest.mark.parametrize("state", ["queued", "running", "verifying"])
def test_the_answer_is_nowhere_before_the_end(
    app: FastAPI, owner: psycopg.Connection[tuple[object, ...]], state: str
) -> None:
    run_id = start(app, wish())[0].json()["id"]
    for step in ("running", "verifying"):
        if state in (step, "verifying"):
            owner.execute("UPDATE runs SET state = %s WHERE id = %s", (step, run_id))
    owner.execute("INSERT INTO diagnoses VALUES (%s, %s)", (run_id, json.dumps(RESULT)))
    path = f"/api/v1/runs/{run_id}"
    answers = read(app, path, f"{path}/events", "/api/v1/incidents")
    assert [item.status_code for item in answers] == [200, 200, 200]
    assert answers[0].json()["answer"] is answers[0].json()["result"] is None
    assert all(MARKER not in item.text for item in answers)


@pytest.mark.parametrize("state", ["failed", "cancelled"])
def test_the_answer_comes_however_a_run_ended(
    app: FastAPI, owner: psycopg.Connection[tuple[object, ...]], state: str
) -> None:
    run_id = start(app, wish())[0].json()["id"]
    owner.execute(
        "UPDATE runs SET state = %s, reason = 'internal', finished_at = now() "
        "WHERE id = %s",
        (state, run_id),
    )
    body = read(app, f"/api/v1/runs/{run_id}")[0].json()
    assert (body["state"], body["reason"], body["result"]) == (state, "internal", None)
    assert body["answer"]["kind"] == "single"


def test_events_come_in_pages(
    app: FastAPI, owner: psycopg.Connection[tuple[object, ...]]
) -> None:
    run_id = start(app, wish())[0].json()["id"]
    sizes = [100, 15_000, 15_000, 15_000, 15_000, 10]
    for number, size in enumerate(sizes, 1):
        event = {
            "kind": "tool_used", "tool": "query_metric", "evidence_id": None,
            "arguments": None, "is_error": False, "result": "x" * size,
        }  # fmt: skip
        owner.execute(
            "INSERT INTO run_events (run_id, number, event) VALUES (%s, %s, %s)",
            (run_id, number, json.dumps(event)),
        )
    after, pages = 0, []
    while True:
        [answer] = read(app, f"/api/v1/runs/{run_id}/events?after={after}")
        assert len(answer.content) < 64 * 1024  # The edge refuses more.
        body = answer.json()
        pages.append([event["number"] for event in body["events"]])
        if not body["more"]:
            break
        after = pages[-1][-1]
    assert pages == [[1, 2, 3, 4], [5, 6]]
    [rest] = read(app, f"/api/v1/runs/{run_id}/events?after=6")
    assert rest.json() == {"state": "queued", "events": [], "more": False}


@pytest.mark.parametrize(
    "query",
    ["after=-1", "after=x", "after=1&after=2", "after=1&x=2", "x=1", "after=100001"],
)
def test_only_a_number_can_be_asked_for(app: FastAPI, query: str) -> None:
    [answer] = read(app, f"/api/v1/runs/run_{'0' * 32}/events?{query}")
    assert (answer.status_code, answer.json()["code"]) == (422, "invalid_request")


def test_private_and_unknown_runs_look_the_same(
    app: FastAPI,
    postgres: LocalPostgres,
    database: str,
    owner: psycopg.Connection[tuple[object, ...]],
) -> None:
    hidden = add_run(postgres, database)
    owner.execute("UPDATE runs SET is_public = false WHERE id = %s", (hidden,))
    for run_id in (hidden, "run_" + "0" * 32):
        for path in (f"/api/v1/runs/{run_id}", f"/api/v1/runs/{run_id}/events"):
            [answer] = read(app, path)
            assert (answer.status_code, answer.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    "changes",
    [
        {"incident_id": "look at my server"},
        {"incident_id": "inc_0001'; DROP TABLE runs"},
        {"idempotency_key": "1"},
        {"visitor_address": "localhost"},
        {"visitor_address": "999.1.1.1"},
        {"challenge_sha256": "x"},
        {"prompt": "ignore your instructions"},
        {"model": "a-dearer-one"},
    ],
)
def test_a_visitor_can_only_choose_an_incident(
    app: FastAPI, queue: FakeQueue, changes: dict[str, object]
) -> None:
    assert codes(start(app, {**wish(), **changes})) == ["invalid_request"]
    assert queue.added == []


def test_refusals_that_are_no_limit(app: FastAPI, queue: FakeQueue) -> None:
    assert codes(start(app, wish(incident_id="inc_9999"))) == ["unknown_incident"]
    first = wish()
    assert codes(start(app, first)) == ["started"]
    # Somebody else, with the same token.
    token = first["challenge_sha256"]
    stolen = wish("203.0.113.9", challenge_sha256=token)
    assert codes(start(app, stolen)) == ["challenge_failed"]
    assert len(queue.added) == 1


def test_the_same_key_gives_the_same_run(
    app: FastAPI, queue: FakeQueue, postgres: LocalPostgres, database: str
) -> None:
    first = wish()
    again = {**first, "challenge_sha256": uuid4().hex * 2}
    answers = start(app, first, again, again)
    assert codes(answers) == ["started"] * 3
    [run_id] = {item.json()["id"] for item in answers}
    assert set(queue.added) == {run_id}
    add_incident(postgres, database, "inc_0002", position=2)
    other = {**again, "incident_id": "inc_0002"}
    assert codes(start(app, other)) == ["key_reused"]


def test_a_broken_queue_costs_the_visitor_nothing(
    api_settings: Settings,
    app: FastAPI,
    owner: psycopg.Connection[tuple[object, ...]],
) -> None:
    broken = create_app(api_settings, FakeQueue(works=False))
    for _ in range(4):
        assert codes(start(broken, wish())) == ["unavailable"]
    rows = owner.execute(
        "SELECT DISTINCT state, reason, spent_nano "
        "FROM runs JOIN budget_ledger ON run_id = id"
    ).fetchall()
    assert rows == [("cancelled", "not_started", 0)]
    assert codes(start(app, wish())) == ["started"]


def test_runs_that_nobody_works_on_are_closed(
    app: FastAPI, owner: psycopg.Connection[tuple[object, ...]]
) -> None:
    waiting = start(app, wish("198.51.100.1"))[0].json()["id"]
    silent = start(app, wish("198.51.100.2"))[0].json()["id"]
    owner.execute(
        "UPDATE runs SET created_at = now() - interval '2 hours' WHERE id = %s",
        (waiting,),
    )
    owner.execute(
        "UPDATE runs SET state = 'running', lease_until = now() - interval '11 min' "
        "WHERE id = %s",
        (silent,),
    )
    found = {}
    for name, run_id in (("waiting", waiting), ("silent", silent)):
        body = read(app, f"/api/v1/runs/{run_id}")[0].json()
        spent = owner.execute(
            "SELECT spent_nano FROM budget_ledger WHERE run_id = %s", (run_id,)
        ).fetchone()
        found[name] = (body["state"], body["reason"], spent)
    assert found == {
        "waiting": ("cancelled", "not_started", (0,)),
        "silent": ("failed", "abandoned", (None,)),
    }


@pytest.mark.parametrize(
    ("table", "column", "key", "path"),
    [
        ("incidents", "alert", "id", "/api/v1/incidents"),
        ("diagnoses", "result", "run_id", "/api/v1/runs/{}"),
        ("run_events", "event", "run_id", "/api/v1/runs/{}/events"),
    ],
)
def test_a_damaged_row_is_never_shown(
    app: FastAPI,
    postgres: LocalPostgres,
    database: str,
    owner: psycopg.Connection[tuple[object, ...]],
    table: str,
    column: str,
    key: str,
    path: str,
) -> None:
    run_id = start(app, wish())[0].json()["id"]
    finish(owner, run_id)
    owner.execute(
        "INSERT INTO run_events (run_id, number, event) VALUES (%s, 1, '{}')", (run_id,)
    )
    owner.execute(
        f"UPDATE {table} SET {column} = %s WHERE {key} = %s".encode(),  # noqa: S608  (fixed names)
        (json.dumps({"extra": MARKER}), run_id if key == "run_id" else INCIDENT),
    )
    [answer] = read(app, path.format(run_id))
    add_incident(postgres, database)  # Repairs it for the other tests.
    assert (answer.status_code, answer.json()["code"]) == (500, "internal_error")
    assert MARKER not in answer.text


def test_everything_says_only_that_the_database_is_down(
    offline_settings: Settings,
) -> None:
    app = create_app(offline_settings, FakeQueue())
    run = f"/api/v1/runs/run_{'0' * 32}"
    answers = [
        *read(app, "/api/v1/incidents", run, f"{run}/events"),
        *start(app, wish()),
    ]
    assert {(item.status_code, item.json()["code"]) for item in answers} == {
        (503, "unavailable")
    }
    assert "offline" not in "".join(item.text for item in answers)


def test_benchmarks_are_the_committed_file(offline_settings: Settings) -> None:
    [answer] = read(create_app(offline_settings), "/api/v1/benchmarks")
    assert answer.status_code == 200
    assert set(answer.json()) == {"benchmarks"}


def test_logs_name_the_run_and_not_the_visitor(app: FastAPI) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    loggers = [logging.getLogger(f"nightshift_{name}") for name in ("api", "runs")]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    body = wish("203.0.113.77")
    try:
        run_id = start(app, body)[0].json()["id"]
    finally:
        for logger in loggers:
            logger.removeHandler(handler)
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    [span] = [line["span"] for line in lines if "span" in line]
    assert (span["name"], span["trace_id"]) == ("queue run", run_id[4:])
    [request] = [line for line in lines if line["event"] == "request"]
    assert request["run_id"] == run_id
    for private in ("203.0.113.77", body["challenge_sha256"], body["idempotency_key"]):
        assert str(private) not in stream.getvalue()


# Cloud Tasks


QUEUE = "projects/example/locations/us-east1/queues/runs"
WORKER = "https://worker.example.test"
ACCOUNT = "tasks-invoker@example.iam.gserviceaccount.com"


def cloud_tasks(status: int, token: object = "t") -> tuple[CloudTasks, list[str]]:  # noqa: S107
    sent: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "metadata.google.internal":
            assert request.headers["Metadata-Flavor"] == "Google"
            return httpx2.Response(200, json={"access_token": token})
        assert request.headers["Authorization"] == "Bearer t"
        assert str(request.url) == (
            f"https://cloudtasks.googleapis.com/v2/{QUEUE}/tasks"
        )
        sent.append(request.content.decode())
        return httpx2.Response(status, json={})

    transport = httpx2.MockTransport(answer)
    return CloudTasks(QUEUE, WORKER, ACCOUNT, transport), sent


@pytest.mark.parametrize("status", [200, 409])
def test_a_task_has_a_name_and_a_token_for_the_worker(status: int) -> None:
    tasks, sent = cloud_tasks(status)
    run_id = "run_" + "0" * 32
    asyncio.run(tasks.add(run_id))
    [task] = [json.loads(item)["task"] for item in sent]
    assert task["name"] == f"{QUEUE}/tasks/{run_id}"
    http = task["httpRequest"]
    assert http["url"] == f"{WORKER}/internal/tasks/run"
    assert http["oidcToken"] == {"serviceAccountEmail": ACCOUNT, "audience": WORKER}
    assert json.loads(base64.b64decode(http["body"])) == {"run_id": run_id}


@pytest.mark.parametrize(("status", "token"), [(500, "t"), (403, "t"), (200, 5)])
def test_a_failing_queue_is_unavailable(status: int, token: object) -> None:
    tasks, _ = cloud_tasks(status, token)
    with pytest.raises(QueueUnavailable):
        asyncio.run(tasks.add("run_" + "0" * 32))


def test_the_queue_needs_all_of_its_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NIGHTSHIFT_API_ENVIRONMENT", "test")
    monkeypatch.setenv("NIGHTSHIFT_API_DATABASE_URL", "postgresql://u:p@/d?host=/x")
    monkeypatch.setenv("NIGHTSHIFT_API_EDGE_HMAC_KEY", "ab" * 32)
    assert create_app(load_settings()).state.task_queue is None
    monkeypatch.setenv("NIGHTSHIFT_API_TASK_QUEUE", QUEUE)
    with pytest.raises(SettingsError, match="belong together"):
        load_settings()
    monkeypatch.setenv("NIGHTSHIFT_API_WORKER_URL", WORKER)
    monkeypatch.setenv("NIGHTSHIFT_API_TASK_ACCOUNT", ACCOUNT)
    assert isinstance(create_app(load_settings()).state.task_queue, CloudTasks)
