"""The journal of a run in Postgres, for packages/agent (AGT-10).

A step, its public events and the renewed lease are saved in one transaction. So the
public timeline can't show a step that a restarted run would do again.
"""

from collections.abc import Callable

from pydantic import ValidationError

from nightshift_agent.budget import Role
from nightshift_agent.steps import CallOpened, Record
from nightshift_agent.store import StoreError
from nightshift_runs.events import MAX_EVENT_BYTES
from nightshift_runs.states import RunState
from nightshift_worker.database import Connection, Database
from nightshift_worker.lease import Lease, move, renew
from nightshift_worker.publish import Publisher


class PostgresStore:
    """Implements RunStore for the one run that the lease is for."""

    def __init__(
        self,
        database: Database,
        lease: Lease,
        publisher: Publisher,
        *,
        model: str,
        saved: Callable[[Record], None] = lambda record: None,
    ) -> None:
        """`saved` is called after each new step, for the trace."""
        self._database = database
        self._lease = lease
        self._publisher = publisher
        self._model = model
        self._saved = saved

    def load(self, run_id: str) -> tuple[Record, ...]:
        self._check(run_id)
        rows = self._database.run(
            lambda connection: connection.execute(
                "SELECT number, step FROM run_steps WHERE run_id = %s ORDER BY number",
                (run_id,),
            ).fetchall()
        )
        try:
            records = tuple(Record.model_validate_json(str(step)) for _, step in rows)
        except ValidationError:
            raise StoreError(f"the saved steps of {run_id} are damaged") from None
        numbers = [number for number, _ in rows]
        if not (
            numbers == [record.index for record in records] == list(range(len(rows)))
        ):
            raise StoreError(f"a saved step of {run_id} is missing")
        for record in records:
            self._publisher.events(record)  # It has to know the earlier calls.
        return records

    def append(self, run_id: str, record: Record) -> None:
        self._check(run_id)
        step = record.model_dump_json(by_alias=True)
        events = [event.model_dump_json() for event in self._publisher.events(record)]
        if any(len(event.encode()) > MAX_EVENT_BYTES for event in events):
            raise StoreError("a public event is too large")

        def work(connection: Connection) -> None:
            renew(connection, self._lease)
            saved = connection.execute(
                "SELECT number, step FROM run_steps WHERE run_id = %s "
                "ORDER BY number DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            if saved == (record.index, step):
                return  # Our own commit broke, and counted.
            expected = int(str(saved[0])) + 1 if saved else 0
            if record.index != expected:
                raise StoreError(
                    f"step {record.index} was refused, step {expected} is next"
                )
            connection.execute(
                "INSERT INTO run_steps VALUES (%s, %s, %s)",
                (run_id, record.index, step),
            )
            for event in events:
                connection.execute(
                    "INSERT INTO run_events (run_id, number, event) SELECT %s, "
                    "coalesce(max(number), 0) + 1, %s FROM run_events "
                    "WHERE run_id = %s",
                    (run_id, event, run_id),
                )
            if record.index == 0:
                connection.execute(
                    "UPDATE runs SET model = %s WHERE id = %s", (self._model, run_id)
                )
            opened = record.step
            if isinstance(opened, CallOpened) and opened.held.role is Role.SECOND_READ:
                move(connection, self._lease, RunState.VERIFYING)

        self._database.run(work)
        self._saved(record)

    def _check(self, run_id: str) -> None:
        if run_id != self._lease.run_id:
            raise StoreError("this store is for another run")
