"""What each role may do to the tables of a run (SEC-18), on a real Postgres."""

from collections.abc import Iterator

import psycopg
import pytest
from api_database import create_api_database, migrate
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from local_postgres import LocalPostgres
from psycopg import errors
from run_rows import INCIDENT, add_incident, add_run, connect

from nightshift_runs.states import FINISHED, RunState, may_follow

# Every right of the two services, on every table and view. The test compares all of
# them, so a new table or right needs a decision here. "c(...)" is for some columns.
RIGHTS = {
    "nightshift_api": {
        "alembic_version": {"SELECT"},
        "budget_ledger": {
            "SELECT",
            "INSERT(day,reserved_nano,reserved_requests,run_id)",
            "UPDATE(spent_nano)",
        },
        "diagnoses": {"SELECT"},
        "finished_answers": {"SELECT"},
        "idempotency_keys": {"SELECT", "INSERT"},
        "incidents": {"SELECT"},
        "llm_switch": {"SELECT"},
        "llm_requests": {"SELECT"},
        "rate_limits": {"SELECT", "INSERT"},
        "run_events": {"SELECT"},
        "runs": {
            "SELECT",
            "INSERT(id,incident_id)",
            "UPDATE(finished_at,reason,state)",
        },
        "settings": {"SELECT"},
        "turnstile_tokens": {"SELECT", "INSERT"},
        "visitor_salts": {"SELECT", "INSERT"},
    },
    "nightshift_worker": {
        "budget_ledger": {"SELECT(reserved_requests,run_id)", "UPDATE(spent_nano)"},
        "diagnoses": {"SELECT", "INSERT"},
        "incidents": {"SELECT"},
        "llm_switch": {"SELECT"},
        "llm_requests": {"SELECT", "INSERT(at,input_tokens,run_id)"},
        "run_events": {"SELECT", "INSERT"},
        "run_steps": {"SELECT", "INSERT"},
        "runs": {
            "SELECT",
            "UPDATE(attempts,finished_at,lease_token,lease_until,model,reason,"
            "started_at,state)",
        },
    },
}


@pytest.fixture
def run_id(postgres: LocalPostgres, database: str) -> str:
    add_incident(postgres, database)
    return add_run(postgres, database)


def test_the_rights_are_exactly_these(postgres: LocalPostgres, database: str) -> None:
    found: dict[str, dict[str, set[str]]] = {}
    with connect(postgres, "migrator", database) as connection:
        for role, table, right in connection.execute(
            """
            SELECT grantee::regrole::text, relname, privilege_type
            FROM pg_class, aclexplode(relacl)
            WHERE relnamespace = 'public'::regnamespace AND grantee <> relowner
            """
        ):
            found.setdefault(str(role), {}).setdefault(str(table), set()).add(
                str(right)
            )
        for role, table, right, columns in connection.execute(
            """
            SELECT grantee::regrole::text, relname, privilege_type,
                   string_agg(attname, ',' ORDER BY attname)
            FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid,
                 aclexplode(attacl)
            WHERE relnamespace = 'public'::regnamespace AND attnum > 0
            GROUP BY 1, 2, 3
            """
        ):
            found.setdefault(str(role), {}).setdefault(str(table), set()).add(
                f"{right}({columns})"
            )
    assert found == RIGHTS


def test_nobody_else_may_call_our_functions(
    postgres: LocalPostgres, database: str
) -> None:
    query = "SELECT has_function_privilege(%s, 'delete_expired()', 'EXECUTE')"
    with connect(postgres, "migrator", database) as connection:
        allowed = {
            role: connection.execute(query, (f"nightshift_{role}",)).fetchone()
            for role in ("api", "worker", "eval")
        }
    assert allowed == {"api": (True,), "worker": (False,), "eval": (False,)}


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM settings",
        "INSERT INTO settings (key, value) VALUES ('llm_enabled', 'true')",
        "UPDATE settings SET value = 'true'",
        "DELETE FROM settings",
        "SELECT * FROM incident_answers",
        "SELECT * FROM finished_answers",
        "UPDATE incidents SET manifest_sha256 = repeat('0', 64)",
        "SELECT * FROM rate_limits",
        "SELECT * FROM visitor_salts",
        "SELECT * FROM idempotency_keys",
        "SELECT * FROM turnstile_tokens",
        "SELECT reserved_nano FROM budget_ledger",
        "UPDATE budget_ledger SET reserved_nano = 1",
        "INSERT INTO budget_ledger VALUES ('x', now(), 1)",
        "INSERT INTO runs (id, incident_id) VALUES ('x', 'y')",
        "UPDATE runs SET incident_id = 'x'",
        "UPDATE runs SET is_public = false",
        "DELETE FROM runs",
        "UPDATE run_steps SET step = ''",
        "DELETE FROM run_steps",
        "UPDATE run_events SET event = ''",
        "DELETE FROM run_events",
        "UPDATE diagnoses SET result = ''",
        "UPDATE budget_ledger SET reserved_requests = 1",
        "DELETE FROM llm_requests",
        "UPDATE llm_requests SET at = now()",
        "SELECT delete_expired()",
        "CREATE TABLE extra (id integer)",
        "CREATE TEMPORARY TABLE extra (id integer)",
        "SET ROLE nightshift_api",
        "SET ROLE nightshift_migrator",
        "ALTER TABLE runs DISABLE TRIGGER runs_state",
    ],
)
def test_the_worker_is_refused(
    postgres: LocalPostgres, database: str, statement: str
) -> None:
    with (
        connect(postgres, "worker", database) as connection,
        pytest.raises(
            (errors.InsufficientPrivilege, errors.ObjectNotInPrerequisiteState)
        ),
    ):
        connection.execute(statement.encode())


@pytest.mark.parametrize("table", ["sessions", "approvals", "users"])
@pytest.mark.parametrize("role", ["worker", "eval"])
def test_later_tables_start_closed(
    postgres: LocalPostgres, database: str, role: str, table: str
) -> None:
    """These come with sign-in and approvals. Nothing gives a role rights ahead."""
    with psycopg.connect(
        postgres.url("nightshift_migrator", database)
    ) as owner:  # Never committed, so other tests don't see the table.
        owner.execute(f"CREATE TABLE {table} (id integer)".encode())
        rights = owner.execute(
            "SELECT bool_or(has_table_privilege(%s, %s, p)) FROM unnest(ARRAY["
            "'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', "
            "'TRIGGER']) p",
            (f"nightshift_{role}", table),
        ).fetchone()
        owner.rollback()
    assert rights == (False,)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM incident_answers",
        "SELECT * FROM run_steps",
        "INSERT INTO run_events VALUES ('x', 1, now(), '')",
        "INSERT INTO diagnoses VALUES ('x', '')",
        "UPDATE runs SET lease_until = now()",
        "INSERT INTO runs (id, incident_id, state) VALUES ('x', 'y', 'completed')",
        "DELETE FROM runs",
        "DELETE FROM rate_limits",
        "DELETE FROM llm_requests",
        "INSERT INTO llm_requests (run_id, at, input_tokens) VALUES ('x', now(), 1)",
        "UPDATE rate_limits SET created_at = now()",
        "UPDATE settings SET value = 'true'",
    ],
)
def test_the_api_is_refused(
    postgres: LocalPostgres, database: str, statement: str
) -> None:
    with (
        connect(postgres, "api", database) as connection,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        connection.execute(statement.encode())


def test_the_answer_shows_only_after_the_end(
    postgres: LocalPostgres, database: str, run_id: str
) -> None:
    query = "SELECT count(*) FROM finished_answers WHERE run_id = %s"
    seen = {}
    with (
        connect(postgres, "api", database) as api,
        connect(postgres, "worker", database) as worker,
    ):
        for state in ("queued", "running", "verifying", "completed"):
            if state != "queued":
                worker.execute(
                    "UPDATE runs SET state = %s, finished_at = "
                    "CASE WHEN %s = 'completed' THEN now() END WHERE id = %s",
                    (state, state, run_id),
                )
            seen[state] = api.execute(query, (run_id,)).fetchone()
    assert seen == {
        "queued": (0,), "running": (0,), "verifying": (0,), "completed": (1,),
    }  # fmt: skip


@pytest.fixture(scope="module")
def shared(
    postgres: LocalPostgres, database: str
) -> Iterator[tuple[psycopg.Connection[tuple[object, ...]], str]]:
    add_incident(postgres, database)
    with connect(postgres, "migrator", database) as connection:
        yield connection, INCIDENT


@hypothesis_settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(st.lists(st.sampled_from(RunState), min_size=1, max_size=8))
def test_the_database_has_the_same_states_as_the_code(
    postgres: LocalPostgres,
    database: str,
    shared: tuple[psycopg.Connection[tuple[object, ...]], str],
    wishes: list[RunState],
) -> None:
    run_id, (connection, _) = add_run(postgres, database), shared
    state = RunState.QUEUED
    for wish in wishes:
        allowed = may_follow(state, wish) or (wish is state and state not in FINISHED)
        try:
            connection.execute(
                "UPDATE runs SET state = %s, finished_at = "
                "CASE WHEN %s THEN now() END WHERE id = %s",
                (wish.value, wish in FINISHED, run_id),
            )
        except errors.CheckViolation:
            assert not allowed, (state, wish)
        else:
            assert allowed, (state, wish)
            state = wish


def test_old_rows_are_deleted_and_new_ones_stay(
    postgres: LocalPostgres, database: str
) -> None:
    add_incident(postgres, database)
    ages = {"now": 0, "8 days": 8, "31 days": 31}
    runs = {name: add_run(postgres, database) for name in ages}
    with connect(postgres, "migrator", database) as owner:
        for name, days in ages.items():
            run = runs[name]
            owner.execute(
                "UPDATE runs SET state = 'cancelled', finished_at = now(), "
                "created_at = now() - make_interval(days => %s) WHERE id = %s",
                (days, run),
            )
            owner.execute(
                "INSERT INTO rate_limits VALUES (%s, repeat('a', 64), "
                "now() - make_interval(days => %s))",
                (run, days),
            )
            owner.execute(
                "INSERT INTO visitor_salts VALUES "
                "((now() AT TIME ZONE 'UTC')::date - %s, repeat('a', 32)::bytea) "
                "ON CONFLICT DO NOTHING",
                (days,),
            )
        with connect(postgres, "api", database) as api:
            api.execute("SELECT delete_expired()")
        left = owner.execute(
            "SELECT id FROM runs WHERE id = ANY(%s)", (list(runs.values()),)
        ).fetchall()
        visitors = owner.execute(
            "SELECT run_id FROM rate_limits WHERE run_id = ANY(%s)",
            (list(runs.values()),),
        ).fetchall()
        salts = owner.execute(
            "SELECT count(*) FROM visitor_salts "
            "WHERE day < (now() AT TIME ZONE 'UTC')::date - 1"
        ).fetchone()
    assert {row[0] for row in left} == {runs["now"], runs["8 days"]}
    assert visitors == [(runs["now"],)]
    assert salts == (0,)


def test_the_previous_api_still_works_after_the_migration(
    postgres: LocalPostgres,
) -> None:
    """The running version reads two tables. A migration may not change those."""
    name = "one_version_back"
    create_api_database(postgres, name)
    query = (
        "SELECT table_name, column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_name IN ('settings', 'alembic_version') ORDER BY 1, 2"
    )
    shapes = []
    for revision in ("0001", "head"):
        migrate(postgres, name, "upgrade", revision)
        with connect(postgres, "api", name) as api:
            shapes.append(api.execute(query.encode()).fetchall())
            api.execute("SELECT version_num FROM alembic_version")
            api.execute("SELECT value FROM settings")
    assert shapes[0] == shapes[1]
    assert len(shapes[0]) == 4
