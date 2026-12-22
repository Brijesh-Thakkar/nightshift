"""Run a throwaway Postgres 18 for tests and local development.

The server listens on a Unix socket inside `.cache/pg/` and on no network port.
Its data is deleted when the context manager exits.
"""

import fcntl
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache" / "pg"
SUPERUSER = "postgres"
PREFIX = "tmp"
SOCKET_NAME = ".s.PGSQL.5432"
# Linux allows 107 characters. Stop earlier, with a message that explains it.
MAX_SOCKET_PATH = 100
START_TIMEOUT_S = 30.0
STOP_TIMEOUT_S = 10.0
DELETE_TIMEOUT_S = 5.0
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class LocalPostgresError(RuntimeError):
    """The local Postgres could not be started or used."""


def find_binaries() -> Path:
    """Locate the bundled binaries without importing the package.

    Importing it touches a runtime directory outside the repository.
    """
    spec = importlib.util.find_spec("pixeltable_pgserver")
    if spec is None or spec.origin is None:
        raise LocalPostgresError("pixeltable-pgserver is missing. Run 'make setup'.")
    binaries = Path(spec.origin).parent / "pginstall18" / "bin"
    if not (binaries / "postgres").is_file():
        raise LocalPostgresError("pixeltable-pgserver has no Postgres 18 binaries.")
    return binaries


@dataclass(frozen=True)
class LocalPostgres:
    folder: Path
    binaries: Path

    def url(self, role: str, database: str) -> str:
        return f"postgresql://{role}@/{database}?host={self.folder}"

    def create_database(self, name: str) -> None:
        self._run("createdb", name)

    def run_sql_file(self, path: Path, database: str) -> None:
        self._run(
            "psql", "--no-psqlrc", "--quiet", "--set=ON_ERROR_STOP=1",
            f"--file={path}", f"--dbname={database}",
        )  # fmt: skip

    def _run(self, program: str, *arguments: str) -> None:
        connection = (f"--host={self.folder}", f"--username={SUPERUSER}")
        run_program(self.binaries / program, *connection, *arguments)


def run_program(program: Path, *arguments: str) -> None:
    # S603: the program comes from the bundled binaries and no shell is used.
    result = subprocess.run(  # noqa: S603
        [str(program), *arguments],
        capture_output=True,
        text=True,
        check=False,
        env=clean_environment(),
    )
    if result.returncode != 0:
        raise LocalPostgresError(f"{program.name} failed: {result.stderr.strip()}")


def clean_environment() -> dict[str, str]:
    """Drop PG* variables, which could point a tool at another server."""
    return {name: value for name, value in os.environ.items() if name[:2] != "PG"}


@contextmanager
def local_postgres(cache: Path = CACHE) -> Iterator[LocalPostgres]:
    """Start a server in a new folder, then always stop it and delete the folder."""
    binaries = find_binaries()
    cache.mkdir(parents=True, exist_ok=True)
    # The name is chosen first, so a signal at any point still finds the folder.
    folder = cache / f"{PREFIX}{uuid4().hex[:8]}"
    lock: int | None = None
    try:
        with locked(cache):
            # Only this user can open the folder. That protects the socket, which
            # accepts any local role without a password.
            folder.mkdir(mode=0o700)
            lock = os.open(folder, os.O_RDONLY)
            fcntl.flock(lock, fcntl.LOCK_EX)
        socket_path = str(folder / SOCKET_NAME)
        if len(socket_path) > MAX_SOCKET_PATH:
            raise LocalPostgresError(
                f"the socket path has {len(socket_path)} characters, but the limit is "
                f"{MAX_SOCKET_PATH}. Move the repository to a shorter path: "
                f"{socket_path}"
            )
        run_program(
            binaries / "initdb",
            f"--pgdata={folder / 'data'}",
            f"--username={SUPERUSER}",
            "--auth-local=trust",
            "--auth-host=reject",
            "--encoding=UTF8",
            "--locale=C",
            "--no-sync",
            "--set=dynamic_shared_memory_type=mmap",
        )
        with running_server(binaries, folder, lock):
            yield LocalPostgres(folder=folder, binaries=binaries)
    finally:
        delete(folder)
        if lock is not None:
            os.close(lock)


@contextmanager
def locked(folder: Path) -> Iterator[None]:
    """Hold an exclusive lock on a folder. The kernel drops it if we are killed."""
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def delete(folder: Path) -> None:
    """Delete a folder, allowing for a stopping program that still writes to it."""
    deadline = time.monotonic() + DELETE_TIMEOUT_S
    while folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def remove_leftovers(cache: Path = CACHE) -> list[Path]:
    """Delete the folders of servers that were killed, and return their paths."""
    if not cache.is_dir():
        return []
    removed = []
    # The lock on the cache keeps another run from creating a folder meanwhile.
    with locked(cache):
        for folder in sorted(cache.glob(f"{PREFIX}*")):
            if folder.is_dir() and not folder.is_symlink() and not is_used(folder):
                delete(folder)
                removed.append(folder)
    return removed


def is_used(folder: Path) -> bool:
    """Check for a live user of the folder.

    The run that made it holds a lock, and Postgres inherits that lock, so it lasts
    until both have ended. Folders made before locks existed are judged by whether
    Postgres still answers on the socket. Process IDs would not do: they can be
    reused, and a sandbox can't see the ones outside it.
    """
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(str(folder / SOCKET_NAME))
        except FileNotFoundError, ConnectionRefusedError:
            return False
        except OSError:
            return True  # Unclear, so keep the folder.
    return True


@contextmanager
def signals_held() -> Iterator[None]:
    """Delay stop signals, so a new process can't start without being recorded."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


@contextmanager
def running_server(binaries: Path, folder: Path, lock: int) -> Iterator[None]:
    log_path = folder / "postgres.log"
    server: subprocess.Popen[bytes] | None = None
    try:
        with log_path.open("wb") as log, signals_held():
            server = start_server(binaries, folder, lock, log)
        wait_until_ready(binaries, folder, server, log_path)
        yield
    finally:
        if server is not None:
            stop(server)


def start_server(
    binaries: Path, folder: Path, lock: int, log: BinaryIO
) -> subprocess.Popen[bytes]:
    # A new session keeps Ctrl+C away from the server, so this code stops it.
    return subprocess.Popen(  # noqa: S603  (bundled binary, no shell)
        [
            str(binaries / "postgres"),
            "-D", str(folder / "data"),
            "-c", "listen_addresses=",
            "-c", f"unix_socket_directories={folder}",
            "-c", "unix_socket_permissions=0700",
            "-c", "dynamic_shared_memory_type=mmap",
            "-c", "shared_buffers=16MB",
            "-c", "max_connections=20",
            "-c", "fsync=off",
        ],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        pass_fds=(lock,),
        env=clean_environment(),
    )  # fmt: skip


def wait_until_ready(
    binaries: Path, folder: Path, server: subprocess.Popen[bytes], log_path: Path
) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            break
        try:
            run_program(
                binaries / "pg_isready", f"--host={folder}", f"--username={SUPERUSER}"
            )
        except LocalPostgresError:
            time.sleep(0.05)
        else:
            return
    log = log_path.read_text(encoding="utf-8", errors="replace")
    raise LocalPostgresError(f"Postgres did not start:\n{log[-2000:]}")


def stop(server: subprocess.Popen[bytes]) -> None:
    if server.poll() is not None:
        return
    # SIGINT asks Postgres for a fast shutdown, which closes open connections.
    server.send_signal(signal.SIGINT)
    try:
        server.wait(STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
