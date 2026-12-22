"""Stopping a dev command must leave no process and no database folder behind."""

import fcntl
import http.client
import os
import shutil
import signal
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from local_postgres import (
    CACHE,
    ROOT,
    SOCKET_NAME,
    is_used,
    local_postgres,
    locked,
    remove_leftovers,
)

MARKER = "NIGHTSHIFT_TEST_RUN"
API_PORT = 8000


def wait_for(condition: Callable[[], bool], what: str, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        time.sleep(0.02)


def answers(port: int, path: str) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        return connection.getresponse().status == 200
    except OSError:
        return False
    finally:
        connection.close()


def folders() -> set[Path]:
    return set(CACHE.iterdir()) if CACHE.is_dir() else set()


def leaked(before: set[Path]) -> list[Path]:
    """Find new folders that nobody holds. Another test run may hold its own."""
    with locked(CACHE):
        return [folder for folder in folders() - before if not is_used(folder)]


def processes(marker: str) -> list[str]:
    """Find every process started by the run, even one that left its group."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if marker.encode() in (entry / "environ").read_bytes():
                command = (entry / "cmdline").read_bytes().replace(b"\0", b" ")
                if command:  # A zombie has none: it ended and holds nothing.
                    found.append(f"{entry.name} {command.decode()}")
        except OSError:
            continue
    return found


@contextmanager
def running(target: str, log: Path) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    marker = uuid.uuid4().hex
    make = shutil.which("make")
    assert make is not None
    with log.open("wb") as output:
        # A new session gives the command its own group, as a terminal would.
        command = subprocess.Popen(  # noqa: S603  (fixed command, no shell)
            [make, target],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, MARKER: marker},
        )
    try:
        yield command, marker
    finally:
        # Only processes of this run, and only if the test failed.
        for line in processes(marker):
            os.kill(int(line.split()[0]), signal.SIGKILL)
        command.wait()


def stop_and_check(
    command: subprocess.Popen[bytes],
    marker: str,
    before: set[Path],
    number: signal.Signals,
    log: Path,
) -> None:
    os.killpg(command.pid, number)
    try:
        command.wait(30)
        # `make` can end before the programs it started.
        wait_for(lambda: not processes(marker), "every process to end", 20)
    except subprocess.TimeoutExpired, pytest.fail.Exception:
        pytest.fail(f"still running: {processes(marker)}\n{log.read_text()}")
    assert leaked(before) == [], log.read_text()


SIGNALS = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]


@pytest.mark.parametrize("number", SIGNALS, ids=lambda number: number.name)
def test_dev_api_stops_cleanly(number: signal.Signals, tmp_path: Path) -> None:
    before, log = folders(), tmp_path / "log"
    with running("dev-api", log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or answers(API_PORT, "/healthz"),
            "the API",
        )
        assert command.poll() is None, log.read_text()
        assert folders() - before
        stop_and_check(command, marker, before, number, log)


@pytest.mark.parametrize("number", SIGNALS, ids=lambda number: number.name)
def test_dev_api_stops_cleanly_while_starting(
    number: signal.Signals, tmp_path: Path
) -> None:
    before, log = folders(), tmp_path / "log"
    with running("dev-api", log) as (command, marker):
        wait_for(lambda: bool(folders() - before), "the database folder")
        stop_and_check(command, marker, before, number, log)


@pytest.fixture
def cache() -> Iterator[Path]:
    """Return an empty folder whose path is short enough for a socket."""
    folder = ROOT / ".cache" / f"t-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder)


def test_removes_a_leftover_folder(cache: Path) -> None:
    leftover = cache / "tmp-old"
    (leftover / "data").mkdir(parents=True)
    assert remove_leftovers(cache) == [leftover]
    assert not leftover.exists()


def test_keeps_a_folder_that_a_live_process_uses(cache: Path) -> None:
    with local_postgres(cache) as server:
        assert remove_leftovers(cache) == []
        assert server.folder.is_dir()


def test_keeps_a_folder_while_only_postgres_is_alive(cache: Path) -> None:
    """After a SIGKILL of Python, Postgres still holds the lock it inherited."""
    folder = cache / "tmp-orphan"
    folder.mkdir()
    lock = os.open(folder, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX)
    sleep = shutil.which("sleep")
    assert sleep is not None
    child = subprocess.Popen([sleep, "60"], pass_fds=[lock])  # noqa: S603
    os.close(lock)
    try:
        assert remove_leftovers(cache) == []
        assert folder.is_dir()
    finally:
        child.kill()
        child.wait()
    assert remove_leftovers(cache) == [folder]


def test_keeps_a_folder_whose_postgres_answers_without_a_lock(cache: Path) -> None:
    """Folders made before locks existed are judged by their socket."""
    folder = cache / "tmp-unlocked"
    folder.mkdir()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(folder / SOCKET_NAME))
        server.listen()
        assert remove_leftovers(cache) == []
        assert folder.is_dir()
    assert remove_leftovers(cache) == [folder]


def test_leaves_files_it_did_not_create(cache: Path) -> None:
    (cache / "notes.txt").touch()
    (cache / "my-folder").mkdir()
    assert remove_leftovers(cache) == []
    assert len(list(cache.iterdir())) == 2
