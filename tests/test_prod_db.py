"""Checks on the production database script (SEC-07, SEC-18, SEC-19).

Neon's owner isn't a superuser, so these run as a role with only CREATEDB and
CREATEROLE, on a real Postgres that checks passwords. gcloud is fake. They can't prove
that Neon or Google Cloud accepts all this. That needs a real account.
"""

import getpass
import os
import re
import signal
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import prod_db
import psycopg
import pytest
from api_database import run_alembic
from deploy import newest_migration
from fake_programs import FakePrograms, Rule
from local_postgres import STOP_SIGNALS, LocalPostgres, local_postgres
from psycopg import sql
from showcase import Item
from sqlalchemy import URL

from nightshift_runs.database_url import has_verified_tls, parse_database_url
from nightshift_worker.bundles import Pins

HOST = "ep-cool-darkness-123456.us-east-2.aws.neon.tech"
OWNER, OWNER_PASSWORD = "neon_owner", "Owner-Password-Marker-1"  # noqa: S105
OWNER_URL = f"postgresql://{OWNER}:{OWNER_PASSWORD}@{HOST}/neondb?sslmode=require"
API, MIGRATOR = "nightshift_api", "nightshift_migrator"
WORKER = "nightshift_worker"
PROJECT = "example-project"


@dataclass(frozen=True)
class LocalServer(prod_db.Server):
    """The same server, reached through a Unix socket instead of TLS."""

    folder: str = ""

    def url(
        self, role: str, password: str, database: str, *, pooled: bool = False
    ) -> str:
        url = URL.create(
            "postgresql", role, password, database=database, query={"host": self.folder}
        )
        return url.render_as_string(hide_password=False)


@pytest.fixture
def postgres() -> Iterator[LocalPostgres]:
    """Start a new server for each test, because roles belong to the whole server."""
    with local_postgres() as server:
        with admin(server) as connection:
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN CREATEDB CREATEROLE PASSWORD {}").format(
                    sql.Identifier(OWNER), sql.Literal(OWNER_PASSWORD)
                )
            )
            connection.execute(
                sql.SQL("CREATE DATABASE neondb OWNER {}").format(sql.Identifier(OWNER))
            )
            # From here on, everyone but the test's own superuser needs a password.
            (server.folder / "data" / "pg_hba.conf").write_text(
                "local all postgres trust\nlocal all all scram-sha-256\n"
            )
            connection.execute("SELECT pg_reload_conf()")
        deadline = time.monotonic() + 10
        while can_log_in(server, OWNER, "wrong", "neondb"):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        yield server


@pytest.fixture
def server(postgres: LocalPostgres) -> LocalServer:
    return LocalServer(HOST, OWNER, OWNER_PASSWORD, "neondb", str(postgres.folder))


@pytest.fixture
def fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakePrograms:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add("gcloud", *gcloud())
    monkeypatch.setenv("PATH", f"{fakes.folder}:{os.environ['PATH']}")
    monkeypatch.setattr(prod_db, "WAIT_S", 0.0)
    return fakes


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch, server: LocalServer) -> dict[str, str]:
    """Answer the questions, and use the local server in place of the real one."""
    given = {"url": OWNER_URL, "confirm": "yes"}
    # main() changes both, so let monkeypatch put them back.
    monkeypatch.setenv("SSL_CERT_FILE", "")
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", lambda _: given["url"])
    monkeypatch.setattr("builtins.input", lambda _="": given["confirm"])

    real = prod_db.parse_server

    def local(text: str) -> LocalServer:
        real(text)
        return server

    monkeypatch.setattr(prod_db, "parse_server", local)
    return given


def gcloud(add: Rule | None = None) -> list[Rule]:
    return [
        Rule("^config get-value core/project", f"{PROJECT}\n"),
        Rule(f"^secrets describe .*--project={PROJECT}", "name\n"),
        add
        or Rule(
            "^secrets versions add ",
            "projects/123/secrets/x/versions/7\n",
            reads_input=True,
        ),
    ]


def admin(postgres: LocalPostgres, database: str = "postgres") -> psycopg.Connection:
    return psycopg.connect(postgres.url("postgres", database), autocommit=True)


def can_log_in(
    postgres: LocalPostgres, role: str, password: str, database: str
) -> bool:
    try:
        psycopg.connect(postgres.url(role, database), password=password).close()
    except psycopg.OperationalError:
        return False
    return True


def role_state(postgres: LocalPostgres, role: str) -> tuple[bool, bool]:
    """Return whether the role may log in, and whether it has a password."""
    with admin(postgres) as connection:
        row = connection.execute(
            "SELECT rolcanlogin, rolpassword IS NOT NULL FROM pg_authid "
            "WHERE rolname = %s",
            (role,),
        ).fetchone()
    assert row is not None
    return row


def revision(postgres: LocalPostgres) -> object:
    with admin(postgres, "nightshift") as connection:
        return connection.execute("SELECT version_num FROM alembic_version").fetchone()


def stored_urls(fakes: FakePrograms) -> list[URL]:
    """Return the URLs that gcloud was given, in order."""
    text = fakes.input("gcloud").replace("postgresql://", "\npostgresql://")
    return [parse_database_url(line) for line in text.split()]


LOCKED = (False, False)


def test_setup_makes_everything(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    capfd: pytest.CaptureFixture[str],
) -> None:
    prod_db.main(["setup"])
    with admin(postgres) as connection:
        owner = connection.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database "
            "WHERE datname = 'nightshift'"
        ).fetchone()
    assert owner == (MIGRATOR,)
    assert revision(postgres) == (newest_migration(),)
    assert role_state(postgres, MIGRATOR) == LOCKED
    assert role_state(postgres, API) == (True, True)
    # The stored URLs are the ones that work, and each service has its own.
    stored = stored_urls(fakes)
    assert [url.username for url in stored] == [API, WORKER]
    passwords = [str(url.password) for url in stored]
    assert can_log_in(postgres, API, passwords[0], "nightshift")
    assert can_log_in(postgres, WORKER, passwords[1], "nightshift")
    assert not can_log_in(postgres, WORKER, passwords[0], "nightshift")
    names = [call[4] for call in fakes.calls() if "versions" in call]
    assert names == ["api-database-url", "worker-database-url"]
    # No secret is printed or given as an argument.
    output = "".join(capfd.readouterr())
    for secret in (OWNER_PASSWORD, *passwords):
        assert secret not in output
        assert not any(secret in " ".join(call) for call in fakes.calls())
    assert HOST in output
    assert "Set database_url_version = 7" in output
    assert "Set worker_database_url_version = 7" in output


def test_the_api_gets_no_more_than_it_has_locally(
    postgres: LocalPostgres, fakes: FakePrograms, answers: dict[str, str]
) -> None:
    prod_db.main(["setup"])
    password = str(stored_urls(fakes)[0].password)
    with psycopg.connect(
        postgres.url(API, "nightshift"), password=password, autocommit=True
    ) as connection:
        connection.execute("SELECT * FROM settings")
        for statement in ("DELETE FROM settings", "CREATE TABLE extra (id integer)"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement.encode())


def test_setup_can_run_again(
    postgres: LocalPostgres, fakes: FakePrograms, answers: dict[str, str]
) -> None:
    prod_db.main(["setup"])
    prod_db.main(["setup"])
    urls = stored_urls(fakes)
    old, new = (str(url.password) for url in (urls[0], urls[2]))
    assert old != new
    assert not can_log_in(postgres, API, old, "nightshift")
    assert can_log_in(postgres, API, new, "nightshift")
    assert role_state(postgres, MIGRATOR) == LOCKED


def test_a_secret_that_is_not_stored_changes_no_password(
    postgres: LocalPostgres, fakes: FakePrograms, answers: dict[str, str]
) -> None:
    """Otherwise the running API would be locked out, and nobody has the new one."""
    prod_db.main(["setup"])
    password = str(stored_urls(fakes)[0].password)
    fakes.add("gcloud", *gcloud(add=Rule("^secrets versions add ", code=1)))
    with pytest.raises(prod_db.ProdDbError, match="gcloud"):
        prod_db.main(["setup"])
    assert can_log_in(postgres, API, password, "nightshift")


def test_migrate_uses_a_fresh_password_and_locks_again(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_db.main(["setup"])
    used: list[str] = []
    real = run_alembic

    def spy(url: str, *command: str) -> None:
        used.append(str(parse_database_url(url).password))
        assert can_log_in(postgres, MIGRATOR, used[-1], "nightshift")
        assert not can_log_in(postgres, MIGRATOR, "wrong", "nightshift")
        real(url, *command)

    monkeypatch.setattr(prod_db, "run_alembic", spy)
    api = role_state(postgres, API)
    prod_db.main(["migrate"])
    prod_db.main(["migrate"])
    assert len(set(used)) == 2
    assert role_state(postgres, MIGRATOR) == LOCKED
    assert role_state(postgres, API) == api
    assert revision(postgres) == (newest_migration(),)


def test_a_failed_migration_leaves_the_migrator_locked(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    capfd: pytest.CaptureFixture[str],
) -> None:
    prod_db.main(["setup"])
    with admin(postgres, "nightshift") as connection:
        # The first migration now meets a table that is already there.
        connection.execute("DELETE FROM alembic_version")
    with pytest.raises(prod_db.ProdDbError, match="DuplicateTable"):
        prod_db.main(["migrate"])
    assert role_state(postgres, MIGRATOR) == LOCKED
    assert OWNER_PASSWORD not in "".join(capfd.readouterr())


def test_an_error_text_never_holds_the_password(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_db.main(["setup"])
    used: list[str] = []

    def fail(url: str, *command: str) -> None:
        used.append(str(parse_database_url(url).password))
        raise RuntimeError(f"alembic failed: {url}")

    monkeypatch.setattr(prod_db, "run_alembic", fail)
    with pytest.raises(prod_db.ProdDbError) as caught:
        prod_db.main(["migrate"])
    assert used[0] not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_a_stopped_migration_leaves_the_migrator_locked(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_db.main(["setup"])
    session: list[psycopg.Connection] = []

    def interrupted(url: str, *command: str) -> None:
        session.append(psycopg.connect(url))
        os.kill(os.getpid(), signal.SIGHUP)  # As when a Cloud Shell tab closes.
        pytest.fail("the signal did not stop it")

    monkeypatch.setattr(prod_db, "run_alembic", interrupted)
    before = {number: signal.getsignal(number) for number in STOP_SIGNALS}
    try:
        with pytest.raises(prod_db.ProdDbError, match="stopped"):
            prod_db.stop_on_signals()
            prod_db.main(["migrate"])
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    assert role_state(postgres, MIGRATOR) == LOCKED
    # A session that was already open is closed too.
    with pytest.raises(psycopg.OperationalError):
        session[0].execute("SELECT 1")


def test_locking_is_tried_again_and_then_explained(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    server: LocalServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_db.main(["setup"])
    real, failures = prod_db.connect, [2]

    def flaky(server: prod_db.Server, database: str) -> psycopg.Connection:
        if failures[0] > 0:
            failures[0] -= 1
            raise prod_db.ProdDbError("no connection")
        return real(server, database)

    with admin(postgres) as connection:
        connection.execute(f"ALTER ROLE {MIGRATOR} LOGIN".encode())
    monkeypatch.setattr(prod_db, "connect", flaky)
    prod_db.lock_migrator(server)
    assert role_state(postgres, MIGRATOR) == LOCKED
    failures[0] = 1000
    with pytest.raises(prod_db.ProdDbError, match="ALTER ROLE nightshift_migrator"):
        prod_db.lock_migrator(server)


def test_migrate_before_setup_says_what_to_run(
    fakes: FakePrograms, answers: dict[str, str]
) -> None:
    with pytest.raises(prod_db.ProdDbError, match="make prod-db"):
        prod_db.main(["migrate"])


@pytest.mark.parametrize("command", ["setup", "migrate", "edge-key", "llm-on"])
@pytest.mark.parametrize("answer", ["", "y", "no"])
def test_nothing_happens_without_a_yes(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    command: str,
    answer: str,
) -> None:
    answers["confirm"] = answer
    with pytest.raises(prod_db.ProdDbError, match="Nothing was changed"):
        prod_db.main([command])
    with admin(postgres) as connection:
        roles = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname LIKE 'nightshift%'"
        ).fetchall()
    assert roles == []
    assert not any("versions" in call for call in fakes.calls())


def test_the_edge_key_goes_only_to_secret_manager(
    fakes: FakePrograms, answers: dict[str, str], capfd: pytest.CaptureFixture[str]
) -> None:
    prod_db.main(["edge-key"])
    key = fakes.input("gcloud")
    assert re.fullmatch(r"[0-9a-f]{64}", key)
    assert fakes.calls()[-1][1:5] == ["secrets", "versions", "add", "edge-hmac-key"]
    output = "".join(capfd.readouterr())
    assert key not in output
    assert PROJECT in output
    assert "edge_hmac_key_version = 7" in output


def test_the_llm_key_goes_only_to_secret_manager(
    fakes: FakePrograms, answers: dict[str, str], capfd: pytest.CaptureFixture[str]
) -> None:
    key = answers["url"] = "made-up-" + "x" * 31
    prod_db.main(["llm-key"])
    assert fakes.input("gcloud") == key
    assert fakes.calls()[-1][1:5] == ["secrets", "versions", "add", "llm-api-key"]
    output = "".join(capfd.readouterr())
    assert key not in output
    assert "llm_api_key_version = 7" in output
    for wrong in ("", "short", f"{key} {key}", OWNER_URL):
        answers["url"] = wrong
        with pytest.raises(prod_db.ProdDbError) as caught:
            prod_db.main(["llm-key"])
        assert wrong == "" or wrong not in str(caught.value)
    assert fakes.input("gcloud") == key


def test_the_switch_works_for_both_services(
    postgres: LocalPostgres, fakes: FakePrograms, answers: dict[str, str]
) -> None:
    prod_db.main(["setup"])

    def seen() -> set[object]:
        found: set[object] = set()
        for role in (API, WORKER):
            with admin(postgres, "nightshift") as connection:
                connection.execute(f"SET ROLE {role}".encode())
                row = connection.execute("SELECT enabled FROM llm_switch").fetchone()
                assert row is not None
                found.add(row[0])
        return found

    assert seen() == {False}  # Nobody spends anything before the first "on".
    prod_db.main(["llm-on"])
    assert seen() == {True}
    answers["confirm"] = "no"  # Off must not wait for an answer.
    prod_db.main(["llm-off"])
    assert seen() == {False}
    # It needed no login of the migrator.
    assert role_state(postgres, MIGRATOR) == LOCKED


def item(incident_id: str, digest: str = "ab") -> Item:
    return Item(incident_id, "easy", "{}", "{}", digest * 32, Path("unused"))


def test_incidents_are_loaded_as_listed(
    postgres: LocalPostgres,
    fakes: FakePrograms,
    answers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_db.main(["setup"])

    def rows() -> list[tuple[object, ...]]:
        with admin(postgres, "nightshift") as connection:
            return connection.execute(
                "SELECT id, position, manifest_sha256 FROM incidents "
                "JOIN incident_answers ON incident_id = id ORDER BY position"
            ).fetchall()

    def load(*items: Item, pinned: bool = True) -> list[tuple[object, ...]]:
        pins = {item.id: item.manifest_sha256 for item in items} if pinned else {}
        found = Pins(release="bundles-1", incidents=pins)
        monkeypatch.setattr(prod_db, "read_pins", lambda: found)
        monkeypatch.setattr(prod_db, "load_showcase", lambda: items)
        prod_db.main(["incidents"])
        return rows()

    first, second, third = "inc_0001", "inc_0002", "inc_0003"
    a, b = "ab" * 32, "cd" * 32
    assert load(item(first), item(second)) == [(first, 1, a), (second, 2, a)]
    # Another order, a new hash, one more and one less, all at once.
    now = [(third, 1, a), (first, 2, b)]
    assert load(item(third), item(first, "cd")) == now
    with pytest.raises(prod_db.ProdDbError, match="make release-files"):
        load(item(second), pinned=False)

    # An incident that somebody has run can't go away, and then nothing changes.
    with admin(postgres, "nightshift") as connection:
        connection.execute(
            "INSERT INTO runs (id, incident_id) VALUES (%s, %s)",
            (f"run_{'0' * 32}", first),
        )
    with pytest.raises(prod_db.ProdDbError, match="ForeignKeyViolation"):
        load(item(third))
    assert rows() == now


def test_stops_early_if_the_secret_does_not_exist(
    postgres: LocalPostgres, fakes: FakePrograms, answers: dict[str, str]
) -> None:
    fakes.add("gcloud", gcloud()[0], Rule("^secrets describe ", code=1))
    with pytest.raises(prod_db.ProdDbError, match="tofu apply"):
        prod_db.main(["setup"])
    with admin(postgres) as connection:
        assert not connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname LIKE 'nightshift%'"
        ).fetchall()


@pytest.mark.parametrize("arguments", [[], ["other"], ["setup", OWNER_URL]])
def test_a_url_as_an_argument_is_refused_and_not_repeated(
    arguments: list[str],
) -> None:
    with pytest.raises(prod_db.ProdDbError) as caught:
        prod_db.main(arguments)
    assert OWNER_PASSWORD not in str(caught.value)


def test_refuses_to_ask_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """getpass would otherwise show the string while it is typed."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(prod_db.ProdDbError, match="terminal"):
        prod_db.ask_server()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not a url",
        OWNER_URL.replace("postgresql", "mysql"),
        OWNER_URL.replace(HOST, "db.example.test"),
        OWNER_URL.replace(HOST, "ep-x.neon.tech.example.test"),
        OWNER_URL.replace(HOST, f"{HOST},db.example.test"),
        OWNER_URL.replace(f":{OWNER_PASSWORD}", ""),
        OWNER_URL.replace(HOST, f"{HOST}:6543"),
        OWNER_URL.replace("/neondb", ""),
    ],
)
def test_bad_connection_strings_are_refused(text: str) -> None:
    with pytest.raises(prod_db.ProdDbError) as caught:
        prod_db.parse_server(text)
    assert OWNER_PASSWORD not in str(caught.value)


def test_a_pooled_address_is_refused() -> None:
    pooled = OWNER_URL.replace("-123456.", "-123456-pooler.")
    with pytest.raises(prod_db.ProdDbError, match="pooler"):
        prod_db.parse_server(pooled)


@pytest.mark.parametrize("extra", ["", "&hostaddr=192.0.2.1&sslrootcert=/x"])
def test_real_addresses_always_verify_the_server(extra: str) -> None:
    server = prod_db.parse_server(OWNER_URL + extra)
    assert OWNER_PASSWORD not in repr(server)
    direct = parse_database_url(server.url("role", "p-w_1", "nightshift"))
    pooled = parse_database_url(server.url("role", "p-w_1", "nightshift", pooled=True))
    for url in (direct, pooled):
        assert has_verified_tls(url)
        assert set(url.query) == {"sslmode", "sslrootcert"}
        assert url.password == "p-w_1"  # noqa: S105
    assert direct.host == HOST
    assert pooled.host == HOST.replace("-123456.", "-123456-pooler.")


def test_connection_settings_come_from_nowhere_else(
    fakes: FakePrograms, answers: dict[str, str]
) -> None:
    prod_db.main(["setup"])
    assert "PGHOSTADDR" not in os.environ
    assert os.environ["SSL_CERT_FILE"] == "/etc/ssl/certs/ca-certificates.crt"


def test_passwords_fit_the_rules_of_neon() -> None:
    passwords = {prod_db.new_password() for _ in range(200)}
    assert len(passwords) == 200
    for password in passwords:
        assert len(password) >= 40
        for kind in ("[a-z]", "[A-Z]", "[0-9]", "[-_]"):
            assert re.search(kind, password)
        assert re.fullmatch(r"[A-Za-z0-9_-]+", password)
        assert not re.search(r"(.)\1\1", password)
