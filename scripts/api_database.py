"""Prepare the API database on the local Postgres: roles, then migrations."""

import subprocess
import sys

from local_postgres import ROOT, LocalPostgres, clean_environment

API = ROOT / "apps" / "api"
URL_VARIABLE = "NIGHTSHIFT_MIGRATION_DATABASE_URL"


def create_api_database(server: LocalPostgres, name: str) -> None:
    server.create_database(name)
    server.run_sql_file(API / "db" / "roles.sql", name)


def migrate(server: LocalPostgres, name: str, *command: str) -> None:
    run_alembic(server.url("nightshift_migrator", name), *command)


def run_alembic(url: str, *command: str) -> None:
    """Run Alembic in its own process, so only that process gets the URL."""
    config = API / "alembic.ini"
    # S603: the command is fixed by the callers in this repository.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "--config", str(config), *command],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
        env={**clean_environment(), URL_VARIABLE: url},
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic failed:\n{result.stderr[-2000:]}")
