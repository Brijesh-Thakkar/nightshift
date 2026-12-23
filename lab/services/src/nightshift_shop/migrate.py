"""Apply the plain SQL migrations, in order and once each."""

import hashlib
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).parent / "migrations"
LOCK = 7_406_101  # Any fixed number. It keeps two runs apart.


class MigrationError(RuntimeError):
    """A migration failed or was changed. The message names only the file."""


def migrate(url: str, folder: Path = MIGRATIONS) -> list[str]:
    """Run what is missing, each file in its own transaction. Return their names."""
    applied = []
    with psycopg.connect(url, autocommit=True, connect_timeout=5) as connection:
        connection.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        connection.execute(
            "CREATE TABLE IF NOT EXISTS public.shop_migrations ("
            "version text PRIMARY KEY, checksum text NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done: dict[str, str] = dict(
            connection.execute(
                "SELECT version, checksum FROM public.shop_migrations"
            ).fetchall()
        )
        for path in sorted(folder.glob("[0-9]*.sql")):
            content = path.read_bytes()
            checksum = hashlib.sha256(content).hexdigest()
            if path.stem in done:
                if done[path.stem] != checksum:
                    raise MigrationError(f"{path.stem} changed after it was applied")
                continue
            try:
                with connection.transaction():
                    connection.execute(content)
                    connection.execute(
                        "INSERT INTO public.shop_migrations (version, checksum)"
                        " VALUES (%s, %s)",
                        (path.stem, checksum),
                    )
            except psycopg.Error as error:
                kind = type(error).__name__
                raise MigrationError(f"{path.stem} failed: {kind}") from error
            applied.append(path.stem)
    return applied
