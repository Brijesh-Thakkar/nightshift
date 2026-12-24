"""Prepare the production database, and store the four secrets (SEC-07, SEC-18).

A person runs this, because it needs the Neon owner's connection string. It asks for
that string with hidden input, keeps it in memory only, and never prints it.

    make prod-db          create the roles and the database, migrate, store both URLs
    make prod-migrate     migrate only
    make prod-edge-key    store a new signing key for the edge Worker
    make prod-llm-key     store the key of the LLM provider
    make prod-incidents   load the incidents of apps/api/db/showcase.json
    make prod-llm-off     stop every call to a model, also in a running investigation
    make prod-llm-on      allow them again
"""

import getpass
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import FrameType
from typing import NoReturn

import psycopg
from api_database import API, run_alembic
from local_postgres import STOP_SIGNALS, clean_environment, signals_held
from psycopg import sql
from showcase import Item, ShowcaseError, load_showcase
from sqlalchemy import URL

from nightshift_runs.database_url import DatabaseUrlError, parse_database_url
from nightshift_worker.bundles import read_pins

DATABASE = "nightshift"
API_ROLE = "nightshift_api"
WORKER_ROLE = "nightshift_worker"
MIGRATOR = "nightshift_migrator"
DATABASE_SECRET = "api-database-url"  # noqa: S105  (a name, not a value)
WORKER_SECRET = "worker-database-url"  # noqa: S105
EDGE_SECRET = "edge-hmac-key"  # noqa: S105
LLM_SECRET = "llm-api-key"  # noqa: S105
# psycopg's own OpenSSL looks for certificates in a folder that doesn't exist. This is
# the list of trusted certificates on Debian, Ubuntu and Cloud Shell.
CERTIFICATES = Path("/etc/ssl/certs/ca-certificates.crt")
NEON_HOST = re.compile(r"(ep-[a-z0-9-]+)((?:\.[a-z0-9-]+)+\.neon\.tech)")
LOCK = f"ALTER ROLE {MIGRATOR} NOLOGIN PASSWORD NULL"
TRIES = 3
WAIT_S = 2.0


class ProdDbError(RuntimeError):
    """The script stopped. The message holds no password."""


@dataclass(frozen=True)
class Server:
    """The Neon server, with its owner's sign-in."""

    host: str
    owner: str
    password: str = field(repr=False)
    database: str

    def url(
        self, role: str, password: str, database: str, *, pooled: bool = False
    ) -> str:
        """Return a URL that always verifies the server (SEC-19)."""
        endpoint, _, domain = self.host.partition(".")
        host = f"{endpoint}-pooler.{domain}" if pooled else self.host
        url = URL.create(
            "postgresql", role, password, host, database=database,
            query={"sslmode": "verify-full", "sslrootcert": "system"},
        )  # fmt: skip
        return url.render_as_string(hide_password=False)


def parse_server(text: str) -> Server:
    """Keep only the parts we need, so no option in the string can weaken TLS."""
    try:
        url = parse_database_url(text.strip())
    except DatabaseUrlError as error:
        raise ProdDbError(f"The connection string is {error}") from None
    match = NEON_HOST.fullmatch(url.host or "")
    if match is None:
        raise ProdDbError("The host is not a Neon address, ep-....neon.tech")
    if match[1].endswith("-pooler"):
        raise ProdDbError(
            'This is the pooled address, with "-pooler" in it. Turn off "Connection '
            'pooling" in Neon and copy the string again'
        )
    if url.port not in (None, 5432):
        raise ProdDbError("The port is not 5432")
    if not (url.username and url.password and url.database):
        raise ProdDbError("The connection string needs a role, a password and a name")
    return Server(match[0], url.username, str(url.password), url.database)


def ask_hidden(question: str) -> str:
    if not sys.stdin.isatty():
        raise ProdDbError("Run this in a terminal. It asks for a secret")
    with warnings.catch_warnings():
        # getpass only warns when it can't hide what is typed. Stop instead.
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(f"{question} (hidden): ")
        except getpass.GetPassWarning:
            raise ProdDbError("This terminal can't hide what you type") from None


def ask_server() -> Server:
    return parse_server(ask_hidden("Neon owner's direct connection string"))


def confirm(*lines: str) -> None:
    print("\n".join(lines))
    if input("Type yes to continue: ").strip() != "yes":
        raise ProdDbError("Nothing was changed")


def new_password() -> str:
    """Make a password with 256 random bits that Neon's rules accept.

    They ask for four kinds of characters, and no character three times in a row.
    """
    while True:
        password = secrets.token_urlsafe(32)
        kinds = ("[a-z]", "[A-Z]", "[0-9]", "[-_]")
        if all(re.search(kind, password) for kind in kinds) and not re.search(
            r"(.)\1\1", password
        ):
            return password


def describe(error: psycopg.Error) -> str:
    """Name the error without its text, which can quote a statement."""
    return f"{type(error).__name__}, SQLSTATE {error.sqlstate or 'none'}"


@contextmanager
def explained(action: str) -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ProdDbError(f"{action} failed ({describe(error)})") from None


def connect(server: Server, database: str) -> psycopg.Connection:
    url = server.url(server.owner, server.password, database)
    try:
        return psycopg.connect(url, connect_timeout=10)
    except psycopg.Error as error:
        reason = "The server's certificate was refused. " * (
            "certificate" in str(error)
        )
        raise ProdDbError(
            f"Can't connect to database {database} on {server.host} as its owner. "
            f"{reason}({describe(error)})"
        ) from None


def set_password(connection: psycopg.Connection, role: str, password: str) -> None:
    # ALTER ROLE takes no parameters. Neon refuses a hashed password, so this sends
    # the plain one inside the TLS connection.
    connection.execute(
        sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password)
        )
    )


def exists(server: Server) -> bool:
    with explained("Looking for the database"):
        with connect(server, server.database) as connection:
            row = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,)
            ).fetchone()
    return row is not None


def create_database(server: Server) -> None:
    """Create the database and the roles. roles.sql then gives it to the migrator."""
    if not exists(server):
        with explained("Creating the database"):
            connection = connect(server, server.database)
            # CREATE DATABASE can't run in a transaction.
            connection.autocommit = True
            with connection:
                connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE))
                )
    with explained("Creating the roles"), connect(server, DATABASE) as connection:
        connection.execute((API / "db" / "roles.sql").read_bytes())


def lock_migrator(server: Server) -> None:
    """Take away the migrator's password and sign-in, and close its sessions."""
    # A second Ctrl+C must not stop this.
    with signals_held():
        for attempt in range(TRIES):
            if attempt:
                time.sleep(WAIT_S)
            try:
                with connect(server, server.database) as connection:
                    connection.execute(LOCK.encode())
                    connection.commit()
                    connection.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE usename = %s",
                        (MIGRATOR,),
                    )
                return
            except ProdDbError, psycopg.Error:
                continue
    raise ProdDbError(
        f"{MIGRATOR} CAN STILL SIGN IN. Run this in Neon's SQL editor now: {LOCK};"
    )


def migrate(server: Server) -> None:
    """Migrate with a password that exists only while this runs."""
    password = new_password()
    try:
        with explained("Opening the migrator's sign-in"):
            with connect(server, server.database) as connection:
                set_password(connection, MIGRATOR, password)
        run_alembic(server.url(MIGRATOR, password, DATABASE), "upgrade", "head")
    except RuntimeError as error:
        raise ProdDbError(str(error).replace(password, "***")) from None
    finally:
        lock_migrator(server)


def gcloud(*arguments: str, given: str | None = None) -> str:
    try:
        result = subprocess.run(  # noqa: S603  (fixed program, no shell)
            ["gcloud", *arguments],  # noqa: S607
            input=given,
            stdin=subprocess.DEVNULL if given is None else None,
            stdout=subprocess.PIPE,
            text=True,
            check=False,
            env=clean_environment(),
        )
    except FileNotFoundError:
        raise ProdDbError("gcloud is missing. Run this in Cloud Shell") from None
    if result.returncode != 0:
        raise ProdDbError(f"gcloud {' '.join(arguments[:3])} failed")
    return result.stdout.strip()


def find_project(secret: str) -> str:
    """Return the current project, after checking that it has the secret."""
    project = gcloud("config", "get-value", "core/project")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
        raise ProdDbError("No project is set. Run gcloud config set project PROJECT_ID")
    try:
        gcloud("secrets", "describe", secret, f"--project={project}")
    except ProdDbError:
        raise ProdDbError(
            f"{project} has no secret {secret}. Run tofu apply first"
        ) from None
    return project


def add_version(project: str, secret: str, value: str) -> str:
    """Store the value through stdin, and return the number of the new version."""
    name = gcloud(
        "secrets", "versions", "add", secret, f"--project={project}",
        "--data-file=-", "--format=value(name)", given=value,
    )  # fmt: skip
    version = name.rpartition("/")[2]
    if not version.isdecimal():
        raise ProdDbError(f"gcloud gave no version number for {secret}")
    return version


def rotate_password(server: Server, project: str, role: str, secret: str) -> str:
    """Give a service a new password, and return the version of the stored URL."""
    password = new_password()
    url = server.url(role, password, DATABASE, pooled=True)
    with explained(f"Changing the password of {role}"):
        # The change is committed only after the secret is stored. So a failure can't
        # leave a password that nobody has.
        with connect(server, DATABASE) as connection:
            set_password(connection, role, password)
            version = add_version(project, secret, url)
    with explained("The URL is stored, but signing in with it"):
        with psycopg.connect(
            url, connect_timeout=10, prepare_threshold=None
        ) as service:
            service.execute("SELECT enabled FROM llm_switch")
    return version


def setup() -> None:
    server = ask_server()
    project = find_project(DATABASE_SECRET)
    find_project(WORKER_SECRET)
    confirm(
        f"Host:    {server.host}",
        f"Project: {project}",
        f"This creates or updates the roles and the database {DATABASE}, and gives",
        "the API and the worker new passwords. Until they are deployed with the new",
        "secret versions, neither can open a new connection.",
    )
    create_database(server)
    print("The roles and the database are ready.")
    migrate(server)
    print(f"The database is migrated, and {MIGRATOR} can't sign in.")
    version = rotate_password(server, project, API_ROLE, DATABASE_SECRET)
    print(f"The API's URL is stored. Set database_url_version = {version}")
    version = rotate_password(server, project, WORKER_ROLE, WORKER_SECRET)
    print(f"The worker's URL is stored. Set worker_database_url_version = {version}")


def migrate_only() -> None:
    server = ask_server()
    confirm(f"Host: {server.host}", f"This migrates the database {DATABASE}.")
    if not exists(server):
        raise ProdDbError(f"There is no database {DATABASE}. Run make prod-db first")
    migrate(server)
    print(f"The database is migrated, and {MIGRATOR} can't sign in.")


def edge_key() -> None:
    project = find_project(EDGE_SECRET)
    confirm(
        f"Project: {project}",
        f"This stores a new signing key in {EDGE_SECRET}. It is used only after you",
        "choose its version.",
    )
    version = add_version(project, EDGE_SECRET, secrets.token_hex(32))
    print(f"The key is stored. Set edge_hmac_key_version = {version}")


def llm_key() -> None:
    project = find_project(LLM_SECRET)
    key = ask_hidden("Gemini API key from AI Studio").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{20,200}", key):
        raise ProdDbError("This doesn't look like an API key")
    confirm(f"Project: {project}", f"This stores the key in {LLM_SECRET}.")
    version = add_version(project, LLM_SECRET, key)
    print(f"The key is stored. Set llm_api_key_version = {version}")


@contextmanager
def as_migrator(server: Server) -> Iterator[psycopg.Connection]:
    """Act as the owner of the tables. No service can write to these."""
    with connect(server, DATABASE) as connection:
        connection.execute(f"SET ROLE {MIGRATOR}".encode())
        yield connection


def switch(on: bool) -> None:
    """Both services look at this before each call to a model (SEC-31)."""
    server = ask_server()
    if on:
        confirm(f"Host: {server.host}", "This lets visitors start live runs.")
    # Off asks nothing more. It has to be quick, and it can't do harm.
    with explained("Changing the switch"), as_migrator(server) as connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES ('llm_enabled', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_at = now()",
            ("true" if on else "false",),
        )
    print(
        "Live runs are on."
        if on
        else "Live runs are off. A running investigation stops within 10 seconds."
    )


def incidents() -> None:
    try:
        items = load_showcase()
    except ShowcaseError as error:
        raise ProdDbError(str(error)) from None
    pinned = read_pins().incidents
    if pinned != {item.id: item.manifest_sha256 for item in items}:
        raise ProdDbError(
            "The worker's bundles.json has other incidents than showcase.json. Run "
            "make release-files first"
        )
    server = ask_server()
    confirm(f"Host: {server.host}", f"Incidents: {', '.join(i.id for i in items)}")
    with explained("Loading the incidents"), as_migrator(server) as connection:
        store_incidents(connection, items)
    print(f"{len(items)} incidents are loaded, with their answers.")


def store_incidents(connection: psycopg.Connection, items: tuple[Item, ...]) -> None:
    """Make the tables hold exactly these. One that already has runs can't go away."""
    # Out of the way, because two incidents can't have the same position for a moment.
    connection.execute("UPDATE incidents SET position = -position")
    for position, item in enumerate(items, 1):
        connection.execute(
            "INSERT INTO incidents VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET position = excluded.position, "
            "difficulty = excluded.difficulty, alert = excluded.alert, "
            "manifest_sha256 = excluded.manifest_sha256",
            (item.id, position, item.difficulty, item.alert, item.manifest_sha256),
        )
        connection.execute(
            "INSERT INTO incident_answers VALUES (%s, %s) "
            "ON CONFLICT (incident_id) DO UPDATE SET answer = excluded.answer",
            (item.id, item.answer),
        )
    connection.execute("DELETE FROM incidents WHERE position < 0")


COMMANDS: dict[str, Callable[[], None]] = {
    "setup": setup,
    "migrate": migrate_only,
    "edge-key": edge_key,
    "llm-key": llm_key,
    "llm-off": partial(switch, False),
    "llm-on": partial(switch, True),
    "incidents": incidents,
}


def main(arguments: list[str]) -> None:
    if len(arguments) != 1 or arguments[0] not in COMMANDS:
        # Don't repeat the arguments. One of them could be a connection string.
        raise ProdDbError(
            "Use one of the make prod-... commands. They take no arguments. A "
            "connection string on the command line is not secret any more"
        )
    # PG* variables could send a connection elsewhere or weaken its checks.
    for name in [name for name in os.environ if name.startswith("PG")]:
        del os.environ[name]
    if not CERTIFICATES.is_file():
        raise ProdDbError(f"{CERTIFICATES} is missing, so no server can be verified")
    os.environ["SSL_CERT_FILE"] = str(CERTIFICATES)
    COMMANDS[arguments[0]]()


def stop(number: int, frame: FrameType | None) -> NoReturn:
    raise ProdDbError("The script was stopped")


def stop_on_signals() -> None:
    for number in STOP_SIGNALS:
        signal.signal(number, stop)


if __name__ == "__main__":
    stop_on_signals()
    try:
        main(sys.argv[1:])
    except (ProdDbError, EOFError) as error:
        print(f"prod-db: {error or 'no answer'}", file=sys.stderr)
        sys.exit(1)
