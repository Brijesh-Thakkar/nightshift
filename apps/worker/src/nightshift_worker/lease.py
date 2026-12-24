"""Who works on a run right now (AGT-11).

A lease has a random token and an end. Every change checks the token, so a worker that
was too slow can't write once another one has taken over.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID, uuid4

from nightshift_runs.limits import LEASE
from nightshift_runs.states import FINISHED, Reason, RunState, before
from nightshift_worker.database import Connection, Database


class LeaseLost(Exception):
    """Another worker has the run, or it has ended. Stop without writing anything."""


class NotTaken(StrEnum):
    FINISHED = "finished"  # Nothing to do. This also covers a run that is gone.
    BUSY = "busy"  # Somebody works on it. Come back later, in case they die.


@dataclass(frozen=True)
class Lease:
    run_id: str
    token: UUID
    incident_id: str
    manifest_sha256: str
    attempt: int
    allowed: bool  # Whether calls to a model are allowed.


def take(database: Database, run_id: str) -> Lease | NotTaken:
    token = uuid4()

    def work(connection: Connection) -> Lease | NotTaken:
        row = connection.execute(
            """
            UPDATE runs SET
                state = CASE state WHEN 'queued' THEN 'running' ELSE state END,
                lease_token = %(token)s, lease_until = now() + %(lease)s,
                attempts = attempts + 1, started_at = coalesce(started_at, now())
            FROM incidents
            WHERE runs.id = %(run)s AND incidents.id = incident_id
              AND finished_at IS NULL
              -- The same token means that our own commit broke, and counted.
              AND (lease_until IS NULL OR lease_until < now()
                   OR lease_token = %(token)s)
            RETURNING incident_id, manifest_sha256, attempts,
                      (SELECT enabled FROM llm_switch)
            """,
            {"token": token, "lease": LEASE, "run": run_id},
        ).fetchone()
        if row is not None:
            incident_id, manifest, attempt, allowed = row
            return Lease(
                run_id,
                token,
                str(incident_id),
                str(manifest),
                int(str(attempt)),
                allowed is True,
            )
        active = connection.execute(
            "SELECT 1 FROM runs WHERE id = %s AND finished_at IS NULL", (run_id,)
        ).fetchone()
        return NotTaken.BUSY if active else NotTaken.FINISHED

    return database.run(work)


def renew(connection: Connection, lease: Lease) -> None:
    """Keep the lease, inside the transaction that depends on it."""
    changed = connection.execute(
        "UPDATE runs SET lease_until = now() + %s "
        "WHERE id = %s AND lease_token = %s AND finished_at IS NULL",
        (LEASE, lease.run_id, lease.token),
    )
    if changed.rowcount != 1:
        raise LeaseLost


def beat(database: Database, lease: Lease) -> bool:
    """Renew the lease and return whether calls to a model are still allowed."""

    def work(connection: Connection) -> bool:
        renew(connection, lease)
        row = connection.execute("SELECT enabled FROM llm_switch").fetchone()
        return row == (True,)

    return database.run(work)


def has_ended(database: Database, run_id: str) -> bool:
    """Whether nobody has to work on this run any more."""
    row = database.run(
        lambda connection: connection.execute(
            "SELECT 1 FROM runs WHERE id = %s AND finished_at IS NULL", (run_id,)
        ).fetchone()
    )
    return row is None


def let_go(database: Database, lease: Lease) -> None:
    """Allow the next delivery of the task to go on at once."""

    def work(connection: Connection) -> None:
        connection.execute(
            "UPDATE runs SET lease_until = now() "
            "WHERE id = %s AND lease_token = %s AND finished_at IS NULL",
            (lease.run_id, lease.token),
        )

    database.run(work)


def move(connection: Connection, lease: Lease, state: RunState) -> None:
    """Change the state if it may follow. A second time changes nothing."""
    connection.execute(
        "UPDATE runs SET state = %s, finished_at = CASE WHEN %s THEN now() END "
        "WHERE id = %s AND lease_token = %s AND state = ANY(%s)",
        (state.value, state in FINISHED, lease.run_id, lease.token,
         list(before(state))),
    )  # fmt: skip


def end(
    database: Database,
    lease: Lease,
    state: RunState,
    reason: Reason | None = None,
    *,
    record: Callable[[Connection], None] = lambda connection: None,
) -> None:
    """End the run, with whatever `record` saves, all or nothing."""

    def work(connection: Connection) -> None:
        done = connection.execute(
            "SELECT 1 FROM runs WHERE id = %s AND lease_token = %s AND state = %s",
            (lease.run_id, lease.token, state.value),
        ).fetchone()
        if done:
            return
        renew(connection, lease)
        record(connection)
        connection.execute(
            "UPDATE runs SET reason = %s WHERE id = %s",
            (reason.value if reason else None, lease.run_id),
        )
        if state is RunState.COMPLETED:
            move(connection, lease, RunState.VERIFYING)
        move(connection, lease, state)

    database.run(work)


def end_without_result(
    database: Database, lease: Lease, state: RunState, reason: Reason
) -> None:
    """End a run that has no result.

    Nobody can say what it cost, so its whole reservation stays spent. The exception is
    a run without a single saved step, which can't have called a model.
    """

    def record(connection: Connection) -> None:
        connection.execute(
            "UPDATE budget_ledger SET spent_nano = 0 WHERE run_id = %s "
            "AND NOT EXISTS (SELECT FROM run_steps WHERE run_steps.run_id = %s)",
            (lease.run_id, lease.run_id),
        )

    end(database, lease, state, reason, record=record)
