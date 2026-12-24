"""The Postgres journal: kill the worker at any step and get the same run (AGT-10)."""

import json
from collections.abc import Iterator

import pytest
from agent_script import Script, fake_gateway, new_toolbox, requests_of
from local_postgres import LocalPostgres
from pydantic import SecretStr
from run_rows import add_incident, add_run, connect
from test_agent_resume import (
    EXPECTED,
    READER,
    RECORDS,
    TRANSCRIPT,
    TURNS,
    DyingStore,
    Killed,
    transcripts,
)
from test_agent_resume import run as investigate_once

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import CallDone, CallLost, RunResult
from nightshift_agent.store import MemoryStore, RunStore, StoreError
from nightshift_runs.events import EVENT, HypothesesChanged, RunEvent, RunStarted
from nightshift_worker.database import Database
from nightshift_worker.lease import Lease, LeaseLost, let_go, take
from nightshift_worker.publish import Publisher
from nightshift_worker.store import PostgresStore


@pytest.fixture
def worker(postgres: LocalPostgres, database: str) -> Iterator[Database]:
    found = Database(SecretStr(postgres.url("nightshift_worker", database)))
    yield found
    found.close()


@pytest.fixture
def run_id(postgres: LocalPostgres, database: str) -> str:
    add_incident(postgres, database)
    return add_run(postgres, database)


def store_for(worker: Database, run_id: str) -> PostgresStore:
    lease = take(worker, run_id)
    assert isinstance(lease, Lease)
    return PostgresStore(worker, lease, Publisher("fake-1", Limits()), model="fake-1")


def go(gateway: Gateway, store: RunStore, run_id: str) -> RunResult:
    return investigate(
        NIGHTSHIFT, gateway, new_toolbox(), store, run_id,
        clock=lambda: 0.0, sleep=lambda seconds: None,
    )  # fmt: skip


def events(postgres: LocalPostgres, database: str, run_id: str) -> list[RunEvent]:
    with connect(postgres, "api", database) as api:
        rows = api.execute(
            "SELECT number, event FROM run_events WHERE run_id = %s ORDER BY number",
            (run_id,),
        ).fetchall()
    assert [number for number, _ in rows] == list(range(1, len(rows) + 1))
    return [EVENT.validate_json(str(event)) for _, event in rows]


@pytest.mark.parametrize("saved", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("step", range(len(RECORDS)))
def test_killed_at_any_step(
    postgres: LocalPostgres,
    database: str,
    worker: Database,
    run_id: str,
    step: int,
    saved: bool,
) -> None:
    first = fake_gateway(Script(TURNS, READER))
    store = store_for(worker, run_id)
    with pytest.raises(Killed):
        go(first, DyingStore(store, step, saved=saved), run_id)
    # The first process is dead. Its lease ends, and a second one takes over.
    with connect(postgres, "migrator", database) as owner:
        owner.execute(
            "UPDATE runs SET lease_until = now() - interval '1 second' WHERE id = %s",
            (run_id,),
        )
    second = fake_gateway(Script(TURNS, READER))
    resumed = store_for(worker, run_id)
    result = go(second, resumed, run_id)

    assert transcripts(first, second) == TRANSCRIPT
    assert result.diagnosis == EXPECTED.diagnosis
    records = resumed.load(run_id)
    calls = len(requests_of(first)) + len(requests_of(second))
    in_call = RECORDS[step].step.kind == ("call_opened" if saved else "call_done")
    # Every finished call is paid once. Only the one that was open can be lost.
    assert calls == len(EXPECTED.calls) + (in_call and not saved)
    assert sum(isinstance(r.step, CallDone) for r in records) == len(EXPECTED.calls)
    assert sum(isinstance(r.step, CallLost) for r in records) == in_call
    if not in_call:
        assert result == EXPECTED
    found = events(postgres, database, run_id)
    assert [e.kind for e in found].count("run_resumed") == in_call
    assert sum(isinstance(event, RunStarted) for event in found) == 1


def test_the_journal_comes_back_unchanged(worker: Database, run_id: str) -> None:
    """The model's blocks must go back to it exactly as they came."""
    memory = MemoryStore()
    store = store_for(worker, run_id)
    go(fake_gateway(Script(TURNS, READER)), store, run_id)
    investigate_once(fake_gateway(Script(TURNS, READER)), memory)
    assert store.load(run_id) == memory.load("run-1") == RECORDS


def test_what_the_public_sees(
    postgres: LocalPostgres, database: str, worker: Database, run_id: str
) -> None:
    go(fake_gateway(Script(TURNS, READER)), store_for(worker, run_id), run_id)
    found = events(postgres, database, run_id)
    kinds = [event.kind for event in found]
    assert kinds[:4] == ["run_started", "tool_used", "tool_used", "triage_done"]
    assert kinds.count("model_called") == len(EXPECTED.calls)
    checks = [event for event in found if event.kind == "answer_checked"]
    assert [check.passed for check in checks] == [False, True]
    [ledger] = [event for event in found if isinstance(event, HypothesesChanged)]
    assert [item.component_id for item in ledger.hypotheses] == [
        "inventory", "postgres", "payment",
    ]  # fmt: skip
    text = json.dumps([event.model_dump(mode="json") for event in found])
    for private in ("thinking", "signature", "NightShift", NIGHTSHIFT.system[:40]):
        assert private not in text


def test_an_old_lease_can_write_nothing(
    postgres: LocalPostgres, database: str, worker: Database, run_id: str
) -> None:
    old = store_for(worker, run_id)
    old.append(run_id, RECORDS[0])
    let_go(worker, old._lease)
    new = store_for(worker, run_id)
    before = new.load(run_id)
    with pytest.raises(LeaseLost):
        old.append(run_id, RECORDS[1])
    assert new.load(run_id) == before
    new.append(run_id, RECORDS[1])


def test_steps_are_saved_in_order_and_once(worker: Database, run_id: str) -> None:
    store = store_for(worker, run_id)
    store.append(run_id, RECORDS[0])
    store.append(run_id, RECORDS[0])  # As after a commit that broke, and counted.
    assert store.load(run_id) == RECORDS[:1]
    with pytest.raises(StoreError, match="step 2 was refused, step 1 is next"):
        store.append(run_id, RECORDS[2])
    other = RECORDS[0].model_copy(update={"elapsed": 5.0})
    with pytest.raises(StoreError, match="step 0 was refused"):
        store.append(run_id, other)
    with pytest.raises(StoreError, match="another run"):
        store.load("run_" + "0" * 32)
