"""Give each request to the model its turn, for all runs together.

Google's free limits hold for the whole project, so the turns are in the database. Every
worker books there under one lock, before it sends anything.
"""

from nightshift_agent.pace import Booked, NoRequestsLeft, next_turn
from nightshift_worker.database import Connection, Database
from nightshift_worker.lease import Lease, renew

# Any number, but the same for every booking.
TURN_LOCK = 0x6E73_7475


class DatabasePace:
    """Implements Pace of packages/agent for one run."""

    def __init__(
        self, database: Database, lease: Lease, *, requests: int, tokens: int
    ) -> None:
        self._database = database
        self._lease = lease
        self._requests = requests
        self._tokens = tokens

    def __call__(self, input_tokens: int) -> float:
        """Return the seconds to wait. A booking that was lost still counts."""
        run_id = self._lease.run_id

        def work(connection: Connection) -> float:
            renew(connection, self._lease)
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (TURN_LOCK,))
            left = connection.execute(
                "SELECT reserved_requests > (SELECT count(*) FROM llm_requests "
                "WHERE llm_requests.run_id = budget_ledger.run_id) "
                "FROM budget_ledger WHERE run_id = %s",
                (run_id,),
            ).fetchone()
            if left != (True,):
                raise NoRequestsLeft
            # In seconds from now, by the database's clock. Workers have their own.
            rows = connection.execute(
                "SELECT extract(epoch FROM at - clock_timestamp())::float8, "
                "input_tokens FROM llm_requests "
                "WHERE at > clock_timestamp() - interval '2 minutes'"
            ).fetchall()
            wait = next_turn(
                [Booked(float(str(at)), int(str(tokens))) for at, tokens in rows],
                0.0,
                input_tokens,
                requests=self._requests,
                tokens=self._tokens,
            )
            connection.execute(
                "INSERT INTO llm_requests (run_id, at, input_tokens) VALUES "
                "(%s, clock_timestamp() + make_interval(secs => %s), %s)",
                (run_id, wait, input_tokens),
            )
            return wait

        return self._database.run(work)
