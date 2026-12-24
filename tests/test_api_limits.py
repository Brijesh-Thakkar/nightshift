"""The limits for public runs hold, also for many requests at once (SEC-29, LLM-04)."""

import asyncio
import datetime
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psycopg
import pytest
from api_runs import FakeQueue, codes, read, start, wish
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from local_postgres import LocalPostgres
from run_rows import add_incident, clear_runs, connect, set_switch

from nightshift_api import run_store
from nightshift_api.app import create_app
from nightshift_api.db import Database
from nightshift_api.run_store import Refusal, Started
from nightshift_api.settings import Settings
from nightshift_api.views import StartRun
from nightshift_api.visitors import normal_address, visitor_hashes
from nightshift_runs.limits import (
    DAILY_BUDGET_NANO,
    RUN_COST_NANO,
    RUN_REQUESTS,
    RUNS_PER_DAY,
    RUNS_PER_VISITOR_HOUR,
)

type Owner = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def owner(postgres: LocalPostgres, database: str) -> Iterator[Owner]:
    add_incident(postgres, database)
    clear_runs(postgres, database)
    set_switch(postgres, database, on=True)
    with connect(postgres, "migrator", database) as connection:
        yield connection
    set_switch(postgres, database, on=False)


def crowd(settings: Settings, bodies: list[dict[str, object]]) -> Counter[str]:
    """Send the requests at once, through four copies of the API."""
    parts = [bodies[number::4] for number in range(4)]
    with ThreadPoolExecutor(4) as pool:
        answers = pool.map(
            lambda part: start(create_app(settings, FakeQueue()), *part), parts
        )
        return Counter(code for part in answers for code in codes(part))


def finish_all(owner: Owner, cost: int) -> None:
    owner.execute("UPDATE budget_ledger SET spent_nano = %s", (cost,))
    owner.execute(
        "UPDATE runs SET state = 'failed', finished_at = now() "
        "WHERE finished_at IS NULL"
    )


def make_older(owner: Owner, minutes: int) -> None:
    """Move finished runs into the past. The trigger would refuse to change them."""
    with owner.transaction():
        owner.execute("ALTER TABLE runs DISABLE TRIGGER runs_state")
        owner.execute(
            "UPDATE runs SET created_at = created_at - make_interval(mins => %s) "
            "WHERE finished_at IS NOT NULL",
            (minutes,),
        )
        owner.execute("ALTER TABLE runs ENABLE TRIGGER runs_state")


def test_one_visitor_at_once(api_settings: Settings, owner: Owner) -> None:
    found = crowd(api_settings, [wish() for _ in range(24)])
    assert found == {"started": 1, "already_running": 23}


def test_many_visitors_at_once_and_the_budget(
    api_settings: Settings, owner: Owner
) -> None:
    """Nobody knows yet what the runs cost, so the worst case has to fit."""
    found = crowd(api_settings, [wish(f"198.51.100.{n}") for n in range(32)])
    affordable = DAILY_BUDGET_NANO // RUN_COST_NANO
    assert affordable < RUNS_PER_DAY
    assert found == {"started": affordable, "daily_limit": 32 - affordable}


def test_many_visitors_at_once_and_the_daily_number(
    api_settings: Settings, owner: Owner
) -> None:
    crowd(api_settings, [wish(f"198.51.100.{n}") for n in range(9)])
    finish_all(owner, 1000)
    found = crowd(api_settings, [wish(f"203.0.113.{n}") for n in range(32)])
    assert found == {"started": RUNS_PER_DAY - 9, "daily_limit": 32 - 6}


def test_three_an_hour(api_settings: Settings, owner: Owner) -> None:
    app = create_app(api_settings, FakeQueue())
    for _ in range(RUNS_PER_VISITOR_HOUR):
        assert codes(start(app, wish())) == ["started"]
        finish_all(owner, 0)
    assert codes(start(app, wish())) == ["visitor_limit"]
    assert codes(start(app, wish("203.0.113.9"))) == ["started"]
    make_older(owner, 61)
    assert codes(start(app, wish())) == ["started"]


def test_midnight_gives_no_new_runs(api_settings: Settings, owner: Owner) -> None:
    app = create_app(api_settings, FakeQueue())
    assert codes(start(app, wish())) == ["started"]
    # Move everything to yesterday: the salt, and so the visitor's hash.
    owner.execute("UPDATE visitor_salts SET day = day - 1")
    assert codes(start(app, wish())) == ["already_running"]


def with_requests(settings: Settings, limit: int) -> Settings:
    return settings.model_copy(update={"llm_requests_per_day": limit})


def test_many_visitors_at_once_and_the_free_requests(
    api_settings: Settings, owner: Owner
) -> None:
    settings = with_requests(api_settings, 3 * RUN_REQUESTS + RUN_REQUESTS - 1)
    found = crowd(settings, [wish(f"198.51.100.{n}") for n in range(24)])
    assert found == {"started": 3, "daily_limit": 21}
    [answer] = read(create_app(settings, FakeQueue()), "/api/v1/incidents")
    assert answer.json()["live"] == "used_up"


def add_requests(owner: Owner, run_id: str, count: int, at: str) -> None:
    owner.execute(
        "INSERT INTO llm_requests (run_id, at, input_tokens) "
        "SELECT %s, CAST(%s AS timestamptz), 1 FROM generate_series(1, %s)",
        (run_id, at, count),
    )


def test_unused_requests_come_back_and_used_ones_do_not(
    api_settings: Settings, owner: Owner
) -> None:
    app = create_app(with_requests(api_settings, RUN_REQUESTS + 5), FakeQueue())
    run_id = start(app, wish("198.51.100.1"))[0].json()["id"]
    assert codes(start(app, wish("198.51.100.2"))) == ["daily_limit"]
    add_requests(owner, run_id, 5, "now")
    finish_all(owner, 0)
    assert codes(start(app, wish("198.51.100.3"))) == ["started"]
    finish_all(owner, 0)
    add_requests(owner, run_id, 1, "now")
    assert codes(start(app, wish("198.51.100.4"))) == ["daily_limit"]


def test_the_requests_of_a_day_end_at_midnight_in_california(
    api_settings: Settings, owner: Owner
) -> None:
    app = create_app(with_requests(api_settings, RUN_REQUESTS), FakeQueue())
    run_id = start(app, wish("198.51.100.1"))[0].json()["id"]
    finish_all(owner, 0)
    [(midnight,)] = owner.execute(
        "SELECT date_trunc('day', now(), 'America/Los_Angeles')"
    ).fetchall()
    assert isinstance(midnight, datetime.datetime)
    before = midnight - datetime.timedelta(seconds=1)
    add_requests(owner, run_id, 9, before.isoformat())
    assert codes(start(app, wish("198.51.100.2"))) == ["started"]
    finish_all(owner, 0)
    add_requests(owner, run_id, 1, midnight.isoformat())
    assert codes(start(app, wish("198.51.100.3"))) == ["daily_limit"]


def test_no_address_is_saved(api_settings: Settings, owner: Owner) -> None:
    address = "198.51.100.200"
    app = create_app(api_settings, FakeQueue())
    assert codes(start(app, wish(address))) == ["started"]
    dump = ""
    for table in (
        "runs", "rate_limits", "visitor_salts", "idempotency_keys",
        "turnstile_tokens", "budget_ledger",
    ):  # fmt: skip
        dump += str(owner.execute(f"SELECT * FROM {table}".encode()).fetchall())  # noqa: S608
    assert address not in dump


def test_one_home_is_one_visitor() -> None:
    assert normal_address("2001:db8:1:2::1") == normal_address("2001:db8:1:2:ffff::9")
    assert normal_address("2001:db8:1:2::1") != normal_address("2001:db8:1:3::1")
    assert normal_address("::ffff:198.51.100.7") == "198.51.100.7"
    with pytest.raises(ValueError, match="does not appear"):
        normal_address("somewhere")


def test_a_hash_needs_both_halves_of_the_key() -> None:
    day = datetime.date(2026, 12, 24)
    base = visitor_hashes(b"k" * 32, {day: b"s" * 32}, "198.51.100.7")
    assert base == visitor_hashes(b"k" * 32, {day: b"s" * 32}, "198.51.100.7")
    for key, salt, address in (
        (b"x" * 32, b"s" * 32, "198.51.100.7"),
        (b"k" * 32, b"x" * 32, "198.51.100.7"),
        (b"k" * 32, b"s" * 32, "198.51.100.8"),
    ):
        assert visitor_hashes(key, {day: salt}, address) != base


# Compare the database with a simple model of the rules


@dataclass
class ModelRun:
    visitor: int
    minutes: int = 0
    active: bool = True
    cost: int = RUN_COST_NANO


def expected(runs: list[ModelRun], visitor: int) -> Refusal | None:
    own = [run for run in runs if run.visitor == visitor]
    if any(run.active for run in own):
        return Refusal.ALREADY_RUNNING
    if sum(run.minutes < 60 for run in own) >= RUNS_PER_VISITOR_HOUR:
        return Refusal.VISITOR_LIMIT
    if (
        len(runs) >= RUNS_PER_DAY
        or sum(run.cost for run in runs) + RUN_COST_NANO > DAILY_BUDGET_NANO
    ):
        return Refusal.DAILY_LIMIT
    return None


STEPS = st.lists(
    st.one_of(
        st.tuples(st.just("start"), st.integers(1, 6)),
        st.tuples(st.just("start"), st.integers(1, 6)),
        st.tuples(st.just("finish"), st.integers(0, RUN_COST_NANO)),
        st.tuples(st.just("finish"), st.integers(0, 1000)),
        st.tuples(st.just("wait"), st.integers(1, 50)),
    ),
    min_size=15,
    max_size=60,
)


@hypothesis_settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(steps=STEPS)
def test_any_order_of_starts_ends_and_waits(
    postgres: LocalPostgres,
    database: str,
    api_settings: Settings,
    owner: Owner,
    steps: list[tuple[str, int]],
) -> None:
    clear_runs(postgres, database)
    runs: list[ModelRun] = []

    async def go() -> None:
        api = Database(api_settings.database_url)
        try:
            for kind, value in steps:
                if kind == "start":
                    async with api.work() as connection:
                        body = StartRun.model_validate(wish(f"198.51.100.{value}"))
                        found = await run_store.start(connection, body, b"k" * 32, 450)
                    refusal = expected(runs, value)
                    if refusal is None:
                        assert isinstance(found, Started)
                        runs.append(ModelRun(value))
                    else:
                        assert found == refusal
                elif kind == "finish":
                    finish_all_active(owner, value)
                    for run in runs:
                        if run.active:
                            run.active, run.cost = False, value
                else:
                    # Only finished ones, or they would be closed as overdue.
                    make_older(owner, value)
                    for run in runs:
                        run.minutes += 0 if run.active else value
        finally:
            await api.dispose()

    asyncio.run(go())
    [(spent,)] = owner.execute(
        "SELECT coalesce(sum(coalesce(spent_nano, reserved_nano)), 0)::bigint "
        "FROM budget_ledger"
    ).fetchall()
    assert spent == sum(run.cost for run in runs)
    assert sum(run.cost for run in runs) <= DAILY_BUDGET_NANO


def finish_all_active(owner: Owner, cost: int) -> None:
    owner.execute(
        "UPDATE budget_ledger SET spent_nano = %s "
        "WHERE run_id IN (SELECT id FROM runs WHERE finished_at IS NULL)",
        (cost,),
    )
    owner.execute(
        "UPDATE runs SET state = 'failed', finished_at = now() "
        "WHERE finished_at IS NULL"
    )
