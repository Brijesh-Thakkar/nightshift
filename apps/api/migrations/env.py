"""Run Alembic migrations as nightshift_migrator."""

import os

from alembic import context
from sqlalchemy import URL, create_engine, pool

from nightshift_runs.database_url import (
    DatabaseUrlError,
    has_verified_tls,
    is_unix_socket,
    parse_database_url,
)

VARIABLE = "NIGHTSHIFT_MIGRATION_DATABASE_URL"


def migration_url() -> URL:
    try:
        url = parse_database_url(os.environ.get(VARIABLE, ""))
    except DatabaseUrlError as error:
        raise RuntimeError(f"{VARIABLE}: {error}") from None
    if not (is_unix_socket(url) or has_verified_tls(url)):
        raise RuntimeError(
            f"{VARIABLE}: use a Unix socket, or sslmode=verify-full with "
            "sslrootcert=system"
        )
    return url


def run_migrations() -> None:
    if context.is_offline_mode():
        raise RuntimeError("offline migrations are not supported")
    engine = create_engine(
        migration_url(),
        poolclass=pool.NullPool,
        hide_parameters=True,
        connect_args={"connect_timeout": 10, "prepare_threshold": None},
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
