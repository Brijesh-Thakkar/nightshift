"""The command that starts one shop service."""

import json
import subprocess
import sys

import pytest
from local_postgres import clean_environment

SECRET = "hunter2"  # noqa: S105  (a marker the tests search for)


def start(*arguments: str, **settings: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  (fixed program)
        [sys.executable, "-m", "nightshift_shop", *arguments],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={**clean_environment(), **settings},
    )


@pytest.mark.parametrize("arguments", [(), ("unknown",), ("cart", "gateway")])
def test_needs_the_name_of_one_command(arguments: tuple[str, ...]) -> None:
    result = start(*arguments)
    assert result.returncode == 2
    assert "gateway" in result.stderr


def test_bad_settings_are_named_but_never_shown() -> None:
    result = start(
        "catalog",
        SHOP_DATABASE_URL=f"mysql://user:{SECRET}@host/db",
        SHOP_PORT="none",
    )
    assert result.returncode == 1
    [line] = [json.loads(line) for line in result.stdout.splitlines()]
    assert line["event"] == "settings_invalid"
    assert line["fields"] == {"reason": "database_url, port, redis_url"}
    assert SECRET not in result.stdout + result.stderr


def test_a_failed_migration_never_shows_the_address() -> None:
    url = f"postgresql://user:{SECRET}@/db?host=/nowhere"
    result = start("migrate", SHOP_OWNER_DATABASE_URL=url)
    assert result.returncode == 1
    line = json.loads(result.stdout)
    assert (line["event"], line["fields"]) == (
        "setup_failed",
        {"error_type": "OperationalError"},
    )
    assert SECRET not in result.stdout + result.stderr
    assert "nowhere" not in result.stdout + result.stderr
