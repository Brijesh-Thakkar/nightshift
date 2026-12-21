"""Checks on the throwaway Postgres used by tests and `make dev-api`."""

import sys
from pathlib import Path

import psycopg
import pytest
from local_postgres import (
    CACHE,
    ROOT,
    SUPERUSER,
    LocalPostgres,
    LocalPostgresError,
    local_postgres,
)


def show(connection: psycopg.Connection, name: str) -> object:
    row = connection.execute("SELECT current_setting(%s)", (name,)).fetchone()
    assert row is not None
    return row[0]


def test_listens_only_on_a_socket_in_the_repository(postgres: LocalPostgres) -> None:
    assert postgres.folder.parent == CACHE
    assert postgres.folder.is_relative_to(ROOT)
    assert postgres.folder.stat().st_mode & 0o077 == 0
    with psycopg.connect(postgres.url(SUPERUSER, "postgres")) as connection:
        assert show(connection, "listen_addresses") == ""
        assert show(connection, "dynamic_shared_memory_type") == "mmap"
        assert str(show(connection, "server_version")).startswith("18.")


def test_never_imports_the_binary_package(postgres: LocalPostgres) -> None:
    assert "pixeltable_pgserver" not in sys.modules


def test_cleans_up_after_a_failure() -> None:
    seen: list[LocalPostgres] = []
    with pytest.raises(ValueError, match="boom"), local_postgres() as server:
        seen.append(server)
        raise ValueError("boom")
    assert not seen[0].folder.exists()
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(seen[0].url(SUPERUSER, "postgres"))


def test_rejects_a_long_socket_path(tmp_path: Path) -> None:
    cache = tmp_path / ("x" * 100)
    with (
        pytest.raises(LocalPostgresError, match="limit is 100"),
        local_postgres(cache),
    ):
        pytest.fail("the server must not start")
    assert list(cache.iterdir()) == []
