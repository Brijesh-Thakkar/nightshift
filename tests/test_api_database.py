"""Database checks for migrations and role rights (SEC-18), on a real Postgres."""

import psycopg
import pytest
from api_database import create_api_database, migrate, run_alembic
from local_postgres import LocalPostgres
from psycopg import errors

API = "nightshift_api"
MIGRATOR = "nightshift_migrator"
TABLES = """
    SELECT tablename FROM pg_catalog.pg_tables
    WHERE schemaname = 'public' ORDER BY tablename
"""


def tables(postgres: LocalPostgres, database: str) -> list[str]:
    with psycopg.connect(postgres.url(MIGRATOR, database)) as connection:
        return [name for (name,) in connection.execute(TABLES)]


def test_upgrade_downgrade_and_upgrade_again(postgres: LocalPostgres) -> None:
    create_api_database(postgres, "migration_cycle")
    assert tables(postgres, "migration_cycle") == []
    migrate(postgres, "migration_cycle", "upgrade", "head")
    everything = tables(postgres, "migration_cycle")
    assert {"alembic_version", "settings"} < set(everything)
    migrate(postgres, "migration_cycle", "downgrade", "base")
    assert tables(postgres, "migration_cycle") == ["alembic_version"]
    migrate(postgres, "migration_cycle", "upgrade", "head")
    assert tables(postgres, "migration_cycle") == everything


def test_migrator_owns_the_database(postgres: LocalPostgres, database: str) -> None:
    with psycopg.connect(postgres.url(MIGRATOR, database)) as connection:
        row = connection.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s",
            (database,),
        ).fetchone()
    assert row == (MIGRATOR,)


def test_roles_have_no_special_rights(postgres: LocalPostgres, database: str) -> None:
    with psycopg.connect(postgres.url(MIGRATOR, database)) as connection:
        rows = connection.execute(
            """
            SELECT rolname FROM pg_roles
            WHERE rolname LIKE 'nightshift%' AND NOT (
                rolsuper OR rolcreatedb OR rolcreaterole
                OR rolreplication OR rolbypassrls
            ) ORDER BY rolname
            """
        ).fetchall()
    names = ["nightshift_api", "nightshift_eval", MIGRATOR, "nightshift_worker"]
    assert [name for (name,) in rows] == names


def test_api_can_read_settings(postgres: LocalPostgres, database: str) -> None:
    with psycopg.connect(postgres.url(MIGRATOR, database)) as connection:
        connection.execute(
            """INSERT INTO settings (key, value) VALUES ('sample', '{"on": true}')"""
        )
    with psycopg.connect(postgres.url(API, database)) as connection:
        row = connection.execute(
            "SELECT value, updated_at IS NOT NULL FROM settings WHERE key = 'sample'"
        ).fetchone()
    assert row == ({"on": True}, True)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO settings (key, value) VALUES ('x', '1')",
        "UPDATE settings SET value = '2'",
        "DELETE FROM settings",
        "TRUNCATE settings",
        "DROP TABLE settings",
        "UPDATE alembic_version SET version_num = 'x'",
        "CREATE TABLE extra (id integer)",
        "CREATE TEMPORARY TABLE extra (id integer)",
        "CREATE SCHEMA extra",
    ],
)
def test_api_cannot_change_anything(
    postgres: LocalPostgres, database: str, statement: str
) -> None:
    with (
        psycopg.connect(postgres.url(API, database)) as connection,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        connection.execute(statement.encode())


@pytest.mark.parametrize("role", ["nightshift_worker", "nightshift_eval"])
@pytest.mark.parametrize("table", ["settings", "alembic_version"])
def test_other_roles_cannot_read(
    postgres: LocalPostgres, database: str, role: str, table: str
) -> None:
    with (
        psycopg.connect(postgres.url(role, database)) as connection,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        connection.execute(f"SELECT * FROM public.{table}".encode())  # noqa: S608


@pytest.mark.parametrize("key", ["", "k" * 101])
def test_setting_keys_have_a_length_limit(
    postgres: LocalPostgres, database: str, key: str
) -> None:
    with (
        psycopg.connect(postgres.url(MIGRATOR, database)) as connection,
        pytest.raises(errors.CheckViolation),
    ):
        connection.execute("INSERT INTO settings (key, value) VALUES (%s, '1')", (key,))


@pytest.mark.parametrize(
    "url",
    [
        "",
        "postgresql://user@db.example.invalid/app",
        "postgresql://user@/app?host=/tmp,db.example.invalid",
        "postgresql://user@/app?host=/tmp&hostaddr=192.0.2.1",
    ],
)
def test_migrations_refuse_a_missing_or_unverified_url(url: str) -> None:
    with pytest.raises(RuntimeError) as caught:
        run_alembic(url, "upgrade", "head")
    assert "NIGHTSHIFT_MIGRATION_DATABASE_URL" in str(caught.value)
    assert "use a Unix socket" in str(caught.value) or not url
    assert "db.example.invalid" not in str(caught.value)
