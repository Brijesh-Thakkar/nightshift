"""The worker service: one delivery, many deliveries, crashes and the off switch.

Each investigation is a real child process, on a real Postgres.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import worker_script
from local_postgres import LocalPostgres
from pydantic import SecretStr
from run_rows import INCIDENT, add_incident, add_run, connect, set_switch
from starlette.testclient import TestClient
from worker_script import ACCOUNT, AUDIENCE, MARK, StandInGoogle, write_incident

from nightshift_runs.limits import RUN_COST_NANO, RUN_REQUESTS
from nightshift_runs.service_settings import Environment
from nightshift_worker import supervisor
from nightshift_worker.app import create_app
from nightshift_worker.database import Database, DatabaseDown
from nightshift_worker.investigation import MakeGateway
from nightshift_worker.lease import Lease, take
from nightshift_worker.settings import Settings
from nightshift_worker.supervisor import Outcome, run_task

GOOGLE = StandInGoogle()
CALLS = len(worker_script.TURNS) + len(worker_script.READER)


@dataclass
class Lab:
    postgres: LocalPostgres
    database: str
    settings: Settings
    mark: Path
    bundle: Path

    def new_run(self, requests: int = RUN_REQUESTS) -> str:
        run_id = add_run(self.postgres, self.database)
        with connect(self.postgres, "api", self.database) as api:
            api.execute(
                "INSERT INTO budget_ledger "
                "(run_id, day, reserved_nano, reserved_requests) "
                "VALUES (%s, (now() AT TIME ZONE 'UTC')::date, %s, %s)",
                (run_id, RUN_COST_NANO, requests),
            )
        return run_id

    def row(self, run_id: str) -> tuple[object, ...]:
        """State, reason, attempts, spent, and whether there is a diagnosis."""
        with connect(self.postgres, "migrator", self.database) as owner:
            found = owner.execute(
                "SELECT state, reason, attempts, spent_nano, "
                "EXISTS (SELECT FROM diagnoses d WHERE d.run_id = runs.id) "
                "FROM runs JOIN budget_ledger b ON b.run_id = runs.id WHERE id = %s",
                (run_id,),
            ).fetchone()
        assert found is not None
        return found

    def calls(self) -> int:
        return len(self.mark.read_text()) if self.mark.exists() else 0

    def expire(self, run_id: str) -> None:
        with connect(self.postgres, "migrator", self.database) as owner:
            owner.execute(
                "UPDATE runs SET lease_until = now() - interval '1 second' "
                "WHERE id = %s",
                (run_id,),
            )

    def deliver(self, make: MakeGateway, run_id: str) -> Outcome:
        return run_task(self.settings, make, run_id)


@pytest.fixture
def lab(
    postgres: LocalPostgres,
    database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Lab]:
    bundle, pins = write_incident(tmp_path / "bundles")
    add_incident(postgres, database, manifest_sha256=pins[INCIDENT])
    set_switch(postgres, database, on=True)
    monkeypatch.setenv(MARK, str(tmp_path / "calls"))
    monkeypatch.delenv("NIGHTSHIFT_GIT_COMMIT", raising=False)
    settings = Settings(
        environment=Environment.TEST,
        database_url=SecretStr(postgres.url("nightshift_worker", database)),
        task_audience=AUDIENCE,
        task_account=ACCOUNT,
        bundle_folder=bundle.parent,
        pins_file=worker_script.write_pins(tmp_path / "pins.json", pins),
        # Many runs share this database, and none of them should wait for the others.
        llm_requests_per_minute=10_000,
        llm_tokens_per_minute=100_000_000,
    )
    yield Lab(postgres, database, settings, tmp_path / "calls", bundle)
    set_switch(postgres, database, on=False)


def in_background(work: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def wait_for(check: Callable[[], bool], seconds: float = 15) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.05)


def test_a_task_runs_to_the_end_and_a_second_one_does_nothing(lab: Lab) -> None:
    run_id = lab.new_run()
    app = create_app(lab.settings, worker_script.good, GOOGLE.certificates)
    with TestClient(app) as client:
        for _ in range(2):
            answer = client.post(
                "/internal/tasks/run",
                json={"run_id": run_id},
                headers={"Authorization": f"Bearer {GOOGLE.token()}"},
            )
            assert (answer.status_code, answer.json()) == (200, {"status": "done"})
            assert lab.calls() == CALLS
    state, reason, attempts, spent, diagnosed = lab.row(run_id)
    assert (state, reason, attempts, diagnosed) == ("completed", None, 1, True)
    assert isinstance(spent, int)
    assert 0 < spent < RUN_COST_NANO


@pytest.mark.parametrize("changes", [None, {"aud": "https://x.example.test"}])
def test_a_wrong_token_starts_nothing(
    lab: Lab, changes: dict[str, object] | None
) -> None:
    run_id = lab.new_run()
    header = {} if changes is None else {
        "Authorization": f"Bearer {GOOGLE.token(**changes)}"
    }  # fmt: skip
    app = create_app(lab.settings, worker_script.good, GOOGLE.certificates)
    with TestClient(app) as client:
        answer = client.post(
            "/internal/tasks/run", json={"run_id": run_id}, headers=header
        )
    assert (answer.status_code, answer.json()) == (401, {"status": "refused"})
    assert lab.row(run_id)[0] == "queued"
    assert lab.calls() == 0


@pytest.mark.parametrize(
    "body",
    ["", "{}", '{"run_id": "x"}', '{"run_id": "run_%s", "x": 1}' % ("0" * 32),
     '{"run_id": "' + "a" * 5000 + '"}'],
)  # fmt: skip
def test_a_wrong_body_is_refused(lab: Lab, body: str) -> None:
    app = create_app(lab.settings, worker_script.good, GOOGLE.certificates)
    with TestClient(app) as client:
        answer = client.post(
            "/internal/tasks/run",
            content=body,
            headers={"Authorization": f"Bearer {GOOGLE.token()}"},
        )
        assert client.get("/docs").status_code == 404
        assert client.get("/internal/tasks/run").status_code == 405
        assert client.get("/health").json() == {"status": "ok"}
    assert answer.status_code == 422


def test_two_deliveries_at_once_do_the_work_once(lab: Lab) -> None:
    run_id = lab.new_run()
    outcomes: list[Outcome] = []
    together = [
        in_background(lambda: outcomes.append(lab.deliver(worker_script.good, run_id)))
        for _ in range(4)
    ]
    for thread in together:
        thread.join(30)
    # The others must come back later, in case the first one dies.
    assert sorted(outcomes) == ["done", "try_again", "try_again", "try_again"]
    assert lab.calls() == CALLS
    assert lab.row(run_id)[:3] == ("completed", None, 1)


def test_a_heartbeat_just_after_the_end_is_no_lost_lease(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run has ended, and its process hasn't exited yet."""
    monkeypatch.setattr(supervisor, "HEARTBEAT_S", 0.05)
    monkeypatch.setattr(supervisor, "main", worker_script.lingers)
    run_id = lab.new_run()
    assert lab.deliver(worker_script.good, run_id) == "done"
    assert lab.row(run_id)[:3] == ("completed", None, 1)


def test_a_killed_investigation_goes_on_where_it_stopped(lab: Lab) -> None:
    run_id = lab.new_run()
    assert lab.deliver(worker_script.dies_in_the_third_call, run_id) == "try_again"
    assert lab.row(run_id)[:2] == ("running", None)
    assert lab.calls() == 3
    assert lab.deliver(worker_script.good, run_id) == "done"
    # The two finished calls weren't made again. Only the open one was.
    assert lab.calls() == CALLS + 1
    assert lab.row(run_id)[:3] == ("completed", None, 2)


def test_a_dead_worker_is_replaced_when_its_lease_ends(lab: Lab) -> None:
    run_id = lab.new_run()
    dead = Database(lab.settings.database_url)
    assert isinstance(take(dead, run_id), Lease)
    dead.close()
    assert lab.deliver(worker_script.good, run_id) == "try_again"
    lab.expire(run_id)
    assert lab.deliver(worker_script.good, run_id) == "done"
    assert lab.row(run_id)[:3] == ("completed", None, 2)


def test_a_run_that_always_crashes_ends(lab: Lab) -> None:
    run_id = lab.new_run()
    outcomes = [lab.deliver(worker_script.always_dies, run_id) for _ in range(4)]
    assert outcomes == ["try_again", "try_again", "done", "done"]
    # What it cost is unknown, so its whole reservation stays spent.
    assert lab.row(run_id) == ("failed", "internal", 3, None, False)
    assert lab.calls() == 3


def test_the_switch_stops_a_running_call_within_ten_seconds(lab: Lab) -> None:
    run_id = lab.new_run()
    outcomes: list[Outcome] = []
    work = in_background(
        lambda: outcomes.append(lab.deliver(worker_script.hangs, run_id))
    )
    wait_for(lambda: lab.calls() == 1)
    started = time.monotonic()
    set_switch(lab.postgres, lab.database, on=False)
    wait_for(lambda: lab.row(run_id)[0] == "cancelled", 10)
    assert time.monotonic() - started < 10
    work.join(5)
    assert outcomes == ["done"]
    assert lab.row(run_id) == ("cancelled", "switched_off", 1, None, False)


def test_nothing_starts_while_the_switch_is_off(lab: Lab) -> None:
    run_id = lab.new_run()
    set_switch(lab.postgres, lab.database, on=False)
    assert lab.deliver(worker_script.good, run_id) == "done"
    assert lab.row(run_id) == ("cancelled", "switched_off", 1, 0, False)
    assert lab.calls() == 0


def test_a_worker_that_cannot_see_the_switch_stops(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heartbeat can't reach the database. The call must not go on unwatched."""

    def down(*_: object) -> bool:
        raise DatabaseDown

    monkeypatch.setattr(supervisor, "beat", down)
    run_id = lab.new_run()
    started = time.monotonic()
    assert lab.deliver(worker_script.hangs, run_id) == "try_again"
    assert time.monotonic() - started < 10
    assert lab.row(run_id)[:2] == ("running", None)


def test_a_lost_lease_stops_the_worker_and_changes_nothing(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supervisor, "HEARTBEAT_S", 0.2)
    run_id = lab.new_run()
    outcomes: list[Outcome] = []
    work = in_background(
        lambda: outcomes.append(lab.deliver(worker_script.hangs, run_id))
    )
    wait_for(lambda: lab.calls() == 1)
    lab.expire(run_id)
    other = Database(lab.settings.database_url)
    taken = take(other, run_id)
    work.join(10)
    assert outcomes == ["try_again"]
    if isinstance(taken, Lease):  # The heartbeat may have renewed it first.
        with connect(lab.postgres, "migrator", lab.database) as owner:
            token = owner.execute(
                "SELECT lease_token FROM runs WHERE id = %s", (run_id,)
            ).fetchone()
        assert token == (taken.token,)
    other.close()


def test_a_model_that_answers_429_and_500_is_asked_again(lab: Lab) -> None:
    run_id = lab.new_run()
    assert lab.deliver(worker_script.fails_twice, run_id) == "done"
    assert lab.row(run_id)[:3] == ("completed", None, 1)
    assert lab.calls() == CALLS + 2


def test_a_model_that_is_down_ends_the_run(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = lab.new_run()
    assert lab.deliver(worker_script.always_fails, run_id) == "done"
    state, _, _, spent, _ = lab.row(run_id)
    assert state == "provider_error"
    assert isinstance(spent, int)


def test_a_damaged_bundle_ends_the_run_before_any_call(lab: Lab) -> None:
    run_id = lab.new_run()
    (lab.bundle / "logs.parquet").write_bytes(b"damaged")
    assert lab.deliver(worker_script.good, run_id) == "done"
    assert lab.row(run_id) == ("failed", "incident_unusable", 1, 0, False)
    assert lab.calls() == 0


def test_a_slow_database_only_delays_the_run(lab: Lab) -> None:
    """Somebody holds the row for a while. Every write has to wait and try again."""
    run_id = lab.new_run()
    outcomes: list[Outcome] = []
    with connect(lab.postgres, "migrator", lab.database) as owner:
        with owner.transaction():
            owner.execute("SELECT 1 FROM runs WHERE id = %s FOR UPDATE", (run_id,))
            work = in_background(
                lambda: outcomes.append(lab.deliver(worker_script.good, run_id))
            )
            time.sleep(6)  # Longer than one statement may take.
            assert lab.calls() == 0
        work.join(30)
    assert outcomes == ["done"]
    assert lab.row(run_id)[0] == "completed"
    assert lab.calls() == CALLS


def test_a_run_makes_no_more_requests_than_were_set_aside(lab: Lab) -> None:
    run_id = lab.new_run(requests=2)
    assert lab.deliver(worker_script.good, run_id) == "done"
    assert lab.row(run_id)[:2] == ("budget_exhausted", None)
    assert lab.calls() == 2


def test_logs_and_traces_hold_no_content(
    lab: Lab, capfd: pytest.CaptureFixture[str]
) -> None:
    run_id = lab.new_run()
    assert lab.deliver(worker_script.good, run_id) == "done"
    lines = [
        json.loads(line)
        for stream in capfd.readouterr()
        for line in stream.splitlines()
        if line.startswith("{")
    ]
    spans = [line["span"] for line in lines if "span" in line]
    assert {line["run_id"] for line in lines} == {run_id}
    assert {span["trace_id"] for span in spans} == {run_id.removeprefix("run_")}
    names = [span["name"] for span in spans]
    assert names.count("chat fake-1") == CALLS
    assert "invoke_agent nightshift" in names
    text = json.dumps(lines)
    for private in ("inventory", "Checkout success", "postgresql://", "password"):
        assert private not in text
    logging.getLogger("nightshift_worker").info("the parent's own logger still works")
