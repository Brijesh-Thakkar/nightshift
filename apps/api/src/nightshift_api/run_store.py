"""Start and read public runs.

A start checks every limit and saves the run in one transaction (SEC-29, LLM-04). One
lock in the database lets only one start happen at a time, so two of them can't both
see the last free place. There are at most 15 a day, so nobody waits for long.
"""

import datetime
import secrets
import time
from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection

from nightshift_api.views import (
    Answer,
    Incident,
    Live,
    Result,
    Run,
    RunEvents,
    StartRun,
)
from nightshift_api.visitors import SALT_BYTES, visitor_hashes
from nightshift_core.alert import Alert
from nightshift_runs.events import EVENT, NumberedEvent
from nightshift_runs.limits import (
    ACTIVE_RUNS_PER_VISITOR,
    DAILY_BUDGET_NANO,
    RUN_COST_NANO,
    RUN_REQUESTS,
    RUNS_PER_DAY,
    RUNS_PER_VISITOR_HOUR,
)
from nightshift_runs.states import Reason, RunState

# Any number, but the same for every start.
START_LOCK = 0x6E73_7274
# Google counts requests from midnight there.
PROVIDER_ZONE = "America/Los_Angeles"
# All 15 runs of a day, one after the other, take less than this.
LONGEST_QUEUE = datetime.timedelta(minutes=90)
# The queue has given up long before.
LONGEST_SILENCE = datetime.timedelta(minutes=10)
# The edge takes 64 KB. One event can have 32 KB, so a page always has room for one.
PAGE_EVENTS = 100
PAGE_BYTES = 48 * 1024


class Refusal(StrEnum):
    SWITCHED_OFF = "switched_off"
    UNKNOWN_INCIDENT = "unknown_incident"
    TOKEN_USED = "token_used"  # noqa: S105  (a reason, not a password)
    KEY_REUSED = "key_reused"
    ALREADY_RUNNING = "already_running"
    VISITOR_LIMIT = "visitor_limit"
    DAILY_LIMIT = "daily_limit"


@dataclass(frozen=True)
class Started:
    run_id: str
    waiting: bool  # Whether it still has to get into the queue.


class DamagedRow(Exception):
    """A row doesn't match its schema. It is never shown."""


async def start(
    connection: AsyncConnection,
    request: StartRun,
    edge_key: bytes,
    requests_per_day: int,
) -> Started | Refusal:
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": START_LOCK}
    )
    # First of all, so that a repeated request gets its run whatever the limits say.
    known = (
        (
            await connection.execute(
                text(
                    "SELECT run_id, incident_id, state FROM idempotency_keys "
                    "JOIN runs ON runs.id = run_id WHERE key = CAST(:key AS uuid)"
                ),
                {"key": request.idempotency_key},
            )
        )
        .mappings()
        .first()
    )
    if known is not None:
        if known["incident_id"] != request.incident_id:
            return Refusal.KEY_REUSED
        return Started(known["run_id"], waiting=known["state"] == RunState.QUEUED)

    await delete_expired(connection)
    await close_overdue(connection)
    if not await switched_on(connection):
        return Refusal.SWITCHED_OFF
    if not await _exists(
        connection, "SELECT 1 FROM incidents WHERE id = :value", request.incident_id
    ):
        return Refusal.UNKNOWN_INCIDENT
    if await _exists(
        connection,
        "SELECT 1 FROM turnstile_tokens WHERE sha256 = :value",
        request.challenge_sha256,
    ):
        return Refusal.TOKEN_USED

    today, hashes = await _hashes(connection, request.visitor_address, edge_key)
    refusal = await _over_a_limit(
        connection, today, list(hashes.values()), requests_per_day
    )
    if refusal is not None:
        return refusal

    run_id = f"run_{uuid4().hex}"
    for statement in (
        "INSERT INTO runs (id, incident_id) VALUES (:run, :incident)",
        "INSERT INTO rate_limits (run_id, visitor_hash) VALUES (:run, :visitor)",
        "INSERT INTO budget_ledger (run_id, day, reserved_nano, reserved_requests) "
        "VALUES (:run, :day, :cost, :requests)",
        "INSERT INTO idempotency_keys (key, run_id) VALUES (CAST(:key AS uuid), :run)",
        "INSERT INTO turnstile_tokens (sha256) VALUES (:token)",
    ):
        await connection.execute(
            text(statement),
            {
                "run": run_id,
                "incident": request.incident_id,
                "visitor": hashes[today],
                "day": today,
                "cost": RUN_COST_NANO,
                "requests": RUN_REQUESTS,
                "key": request.idempotency_key,
                "token": request.challenge_sha256,
            },
        )
    return Started(run_id, waiting=True)


async def _exists(connection: AsyncConnection, query: str, value: str) -> bool:
    return await connection.scalar(text(query), {"value": value}) is not None


async def _hashes(
    connection: AsyncConnection, address: str, edge_key: bytes
) -> tuple[datetime.date, dict[datetime.date, str]]:
    today = await utc_day(connection)
    await connection.execute(
        text("INSERT INTO visitor_salts VALUES (:day, :salt) ON CONFLICT DO NOTHING"),
        {"day": today, "salt": secrets.token_bytes(SALT_BYTES)},
    )
    # Yesterday's too, or a visitor would get three more runs at midnight.
    rows = await connection.execute(
        text("SELECT day, salt FROM visitor_salts WHERE day >= :yesterday"),
        {"yesterday": today - datetime.timedelta(days=1)},
    )
    salts = {row.day: bytes(row.salt) for row in rows}
    return today, visitor_hashes(edge_key, salts, address)


async def _over_a_limit(
    connection: AsyncConnection,
    today: datetime.date,
    visitor: list[str],
    requests_per_day: int,
) -> Refusal | None:
    """A run that never got into the queue doesn't count."""
    own = (
        await connection.execute(
            text(
                "SELECT count(*) FILTER (WHERE finished_at IS NULL) AS active, "
                "count(*) FILTER (WHERE runs.created_at > now() - interval '1 hour' "
                "AND reason IS DISTINCT FROM :not_started) AS recent "
                "FROM rate_limits JOIN runs ON runs.id = run_id "
                "WHERE visitor_hash = ANY(:visitor)"
            ),
            {"visitor": visitor, "not_started": Reason.NOT_STARTED.value},
        )
    ).one()
    if own.active >= ACTIVE_RUNS_PER_VISITOR:
        return Refusal.ALREADY_RUNNING
    if own.recent >= RUNS_PER_VISITOR_HOUR:
        return Refusal.VISITOR_LIMIT
    if not await room_today(connection, today, requests_per_day):
        return Refusal.DAILY_LIMIT
    return None


async def room_today(
    connection: AsyncConnection, today: datetime.date, requests_per_day: int
) -> bool:
    """Whether the worst case of one more run fits into every limit of the day.

    Runs and money count for a UTC day. Requests count for the provider's day. A run
    that hasn't ended holds all of its requests, and then only those that it made.
    """
    day = (
        await connection.execute(
            text(
                "SELECT count(*) FILTER (WHERE reason IS DISTINCT FROM :not_started) "
                "AS runs, coalesce(sum(coalesce(spent_nano, reserved_nano)), 0) "
                "AS spent FROM budget_ledger JOIN runs ON runs.id = run_id "
                "WHERE day = :day"
            ),
            {"day": today, "not_started": Reason.NOT_STARTED.value},
        )
    ).one()
    requests: int = (
        await connection.execute(
            text(
                """
                SELECT (SELECT coalesce(sum(reserved_requests), 0)
                        FROM budget_ledger JOIN runs ON runs.id = run_id
                        WHERE finished_at IS NULL)
                     + (SELECT count(*)
                        FROM llm_requests JOIN runs ON runs.id = run_id
                        WHERE finished_at IS NOT NULL
                          AND at >= date_trunc('day', now(), :zone))
                """
            ),
            {"zone": PROVIDER_ZONE},
        )
    ).scalar_one()
    return (
        day.runs < RUNS_PER_DAY
        and day.spent + RUN_COST_NANO <= DAILY_BUDGET_NANO
        and requests + RUN_REQUESTS <= requests_per_day
    )


async def utc_day(connection: AsyncConnection) -> datetime.date:
    today: datetime.date = (
        await connection.execute(text("SELECT (now() AT TIME ZONE 'UTC')::date"))
    ).scalar_one()
    return today


async def live_state(connection: AsyncConnection, requests_per_day: int) -> Live:
    """What the page says about live runs. Only a start decides."""
    if not await switched_on(connection):
        return Live.OFF
    today = await utc_day(connection)
    if not await room_today(connection, today, requests_per_day):
        return Live.USED_UP
    return Live.OPEN


async def not_started(connection: AsyncConnection, run_id: str) -> None:
    """Close a run that didn't get into the queue. The worker can't take it then."""
    closed = await connection.execute(
        text(
            "UPDATE runs SET state = 'cancelled', reason = :reason, "
            "finished_at = now() WHERE id = :run AND state = 'queued'"
        ),
        {"run": run_id, "reason": Reason.NOT_STARTED.value},
    )
    if closed.rowcount == 1:
        await _give_back(connection, [run_id])


async def _give_back(connection: AsyncConnection, run_ids: list[str]) -> None:
    await connection.execute(
        text("UPDATE budget_ledger SET spent_nano = 0 WHERE run_id = ANY(:runs)"),
        {"runs": run_ids},
    )


async def delete_expired(connection: AsyncConnection) -> None:
    """Delete what may not be kept any longer. The database knows the periods."""
    await connection.execute(text("SELECT delete_expired()"))


class Cleaning:
    """Allows one cleaning an hour. This is no job of its own: without any visitor
    nothing runs, and old rows then stay until the next one comes."""

    EVERY_S = 3600.0

    def __init__(self) -> None:
        self._next = 0.0

    def is_due(self) -> bool:
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + self.EVERY_S
        return True


async def close_overdue(connection: AsyncConnection) -> None:
    """End runs that nobody works on any more, or their visitors stay locked out.

    What an abandoned run cost is unknown, so its whole reservation stays spent.
    """
    waited = await connection.execute(
        text(
            "UPDATE runs SET state = 'cancelled', reason = :reason, "
            "finished_at = now() WHERE state = 'queued' "
            "AND created_at < now() - CAST(:longest AS interval) RETURNING id"
        ),
        {"reason": Reason.NOT_STARTED.value, "longest": LONGEST_QUEUE},
    )
    await _give_back(connection, [row.id for row in waited])
    await connection.execute(
        text(
            "UPDATE runs SET state = 'failed', reason = :reason, "
            "finished_at = now() WHERE state IN ('running', 'verifying') "
            "AND lease_until < now() - CAST(:longest AS interval)"
        ),
        {"reason": Reason.ABANDONED.value, "longest": LONGEST_SILENCE},
    )


async def switched_on(connection: AsyncConnection) -> bool:
    return await connection.scalar(text("SELECT enabled FROM llm_switch")) is True


async def read_incidents(connection: AsyncConnection) -> tuple[Incident, ...]:
    rows = await connection.execute(
        text("SELECT id, difficulty, alert FROM incidents ORDER BY position LIMIT 50")
    )
    try:
        return tuple(
            Incident.model_validate(
                {
                    "id": row.id,
                    "difficulty": row.difficulty,
                    "alert": Alert.model_validate_json(row.alert),
                },
                strict=False,
            )
            for row in rows
        )
    except ValidationError:
        raise DamagedRow("incidents") from None


async def read_run(connection: AsyncConnection, run_id: str) -> Run | None:
    row = await _one(
        connection,
        """
        SELECT id, incident_id, state, reason, model, created_at, started_at,
               finished_at, diagnoses.result, finished_answers.answer,
               (state = 'queued'
                AND created_at < now() - CAST(:queue AS interval))
               OR (finished_at IS NULL
                   AND lease_until < now() - CAST(:silence AS interval)) AS overdue
        FROM runs
        LEFT JOIN diagnoses ON diagnoses.run_id = id AND finished_at IS NOT NULL
        LEFT JOIN finished_answers ON finished_answers.run_id = id
        WHERE id = :run AND is_public
        """,
        {"run": run_id, "queue": LONGEST_QUEUE, "silence": LONGEST_SILENCE},
    )
    if row is None:
        return None
    if row["overdue"]:
        await close_overdue(connection)
        return await read_run(connection, run_id)
    plain = {
        name: row[name] for name in ("id", "incident_id", "state", "reason", "model")
    }
    times = {
        name: row[name] and row[name].astimezone(datetime.UTC)
        for name in ("created_at", "started_at", "finished_at")
    }
    result, answer = row["result"], row["answer"]
    try:
        return Run.model_validate(
            {
                **plain,
                **times,
                "result": Result.model_validate_json(result) if result else None,
                "answer": Answer.model_validate_json(answer) if answer else None,
            },
            strict=False,
        )
    except ValidationError:
        raise DamagedRow("runs") from None


async def read_events(
    connection: AsyncConnection, run_id: str, after: int
) -> RunEvents | None:
    # The state first: if it says finished, the query after it sees every event.
    run = await _one(
        connection,
        "SELECT state FROM runs WHERE id = :run AND is_public",
        {"run": run_id},
    )
    if run is None:
        return None
    # The first event always fits, so a visitor can't get stuck in front of a big one.
    rows = await connection.execute(
        text(
            """
            SELECT number, at, event FROM (
                SELECT number, at, event, row_number() OVER page AS place,
                       sum(octet_length(event)) OVER page AS bytes
                FROM run_events WHERE run_id = :run AND number > :after
                WINDOW page AS (ORDER BY number)
                ORDER BY number LIMIT :most
            ) AS found
            WHERE place = 1 OR bytes <= :bytes ORDER BY number
            """
        ),
        {"run": run_id, "after": after, "most": PAGE_EVENTS, "bytes": PAGE_BYTES},
    )
    try:
        events = tuple(
            NumberedEvent(
                number=row.number,
                at=row.at.astimezone(datetime.UTC),
                event=EVENT.validate_json(row.event),
            )
            for row in rows
        )
    except ValidationError:
        raise DamagedRow("run_events") from None
    last = events[-1].number if events else after
    more = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT FROM run_events "
            "WHERE run_id = :run AND number > :last)"
        ),
        {"run": run_id, "last": last},
    )
    return RunEvents(state=RunState(run["state"]), events=events, more=more is True)


async def _one(
    connection: AsyncConnection, query: str, values: dict[str, object]
) -> RowMapping | None:
    return (await connection.execute(text(query), values)).mappings().first()
