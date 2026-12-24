"""All runs share the provider's limits, also when several workers ask at once."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from local_postgres import LocalPostgres
from pydantic import SecretStr
from run_rows import add_incident, add_run, clear_runs, connect

from nightshift_agent.pace import NoRequestsLeft
from nightshift_worker.database import Database
from nightshift_worker.lease import Lease, LeaseLost, let_go, take
from nightshift_worker.pace import DatabasePace


@pytest.fixture
def new_pace(
    postgres: LocalPostgres, database: str
) -> Callable[[int], tuple[DatabasePace, Database, Lease]]:
    add_incident(postgres, database)
    clear_runs(postgres, database)

    def make(requests: int) -> tuple[DatabasePace, Database, Lease]:
        run_id = add_run(postgres, database)
        with connect(postgres, "api", database) as api:
            api.execute(
                "INSERT INTO budget_ledger "
                "(run_id, day, reserved_nano, reserved_requests) "
                "VALUES (%s, now()::date, 1, %s)",
                (run_id, requests),
            )
        worker = Database(SecretStr(postgres.url("nightshift_worker", database)))
        lease = take(worker, run_id)
        assert isinstance(lease, Lease)
        return DatabasePace(worker, lease, requests=5, tokens=1000), worker, lease

    return make


def test_many_runs_at_once_keep_the_limits(
    postgres: LocalPostgres,
    database: str,
    new_pace: Callable[[int], tuple[DatabasePace, Database, Lease]],
) -> None:
    paces = [new_pace(10) for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda p: [p[0](300) for _ in range(5)], paces))
    for _, worker, _ in paces:
        worker.close()
    with connect(postgres, "migrator", database) as owner:
        [(rows, most)] = owner.execute(
            "SELECT count(*), max(crowd) FROM (SELECT sum(input_tokens) OVER "
            "(ORDER BY at RANGE BETWEEN interval '60 seconds' PRECEDING "
            "AND CURRENT ROW) AS crowd FROM llm_requests) AS found"
        ).fetchall()
    # 300 tokens each, so three fit into a minute, before five requests would.
    assert (rows, most) == (20, 900)


def test_a_run_stops_at_its_reservation(
    new_pace: Callable[[int], tuple[DatabasePace, Database, Lease]],
) -> None:
    pace, worker, _ = new_pace(2)
    assert [pace(1), pace(1)] == [0.0, 0.0]
    with pytest.raises(NoRequestsLeft):
        pace(1)
    worker.close()


def test_an_old_lease_books_nothing(
    new_pace: Callable[[int], tuple[DatabasePace, Database, Lease]],
) -> None:
    pace, worker, lease = new_pace(2)
    let_go(worker, lease)
    assert isinstance(take(worker, lease.run_id), Lease)
    with pytest.raises(LeaseLost):
        pace(1)
    worker.close()
