"""Stopping a dev command must leave no process and no database folder behind."""

import fcntl
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import dev
import export_run
import pytest
from deploy import newest_migration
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
API_PORT, SITE_PORT, SHOP_PORT = 8000, 8787, 8100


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
# Each command, with an address that answers once everything runs.
COMMANDS = {
    "dev-api": (API_PORT, "/healthz"),
    "dev": (SITE_PORT, "/api/v1/status"),
    "shop": (SHOP_PORT, "/api/products"),
}


@pytest.mark.parametrize("target", COMMANDS)
@pytest.mark.parametrize("number", SIGNALS, ids=lambda number: number.name)
def test_stops_cleanly(target: str, number: signal.Signals, tmp_path: Path) -> None:
    before, log = folders(), tmp_path / "log"
    with running(target, log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or answers(*COMMANDS[target]), target
        )
        assert command.poll() is None, log.read_text()
        assert folders() - before
        stop_and_check(command, marker, before, number, log)


@pytest.mark.parametrize("target", COMMANDS)
@pytest.mark.parametrize("number", SIGNALS, ids=lambda number: number.name)
def test_stops_cleanly_while_starting(
    target: str, number: signal.Signals, tmp_path: Path
) -> None:
    before, log = folders(), tmp_path / "log"
    with running(target, log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or bool(folders() - before),
            "the database folder",
        )
        assert command.poll() is None, log.read_text()
        stop_and_check(command, marker, before, number, log)


def request(port: int, path: str) -> tuple[int, dict[str, str], str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read().decode()
    finally:
        connection.close()


def listeners() -> set[str]:
    """Return the local addresses that listen on TCP, as the kernel writes them."""
    found = set()
    for name in ("tcp", "tcp6"):
        for line in Path("/proc/net", name).read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "0A":
                found.add(fields[1])
    return found


def test_the_site_works_from_page_to_database(tmp_path: Path) -> None:
    before, listening, log = folders(), listeners(), tmp_path / "log"
    with running("dev", log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or answers(*COMMANDS["dev"]), "the site"
        )
        assert command.poll() is None, log.read_text()

        status, headers, body = request(SITE_PORT, "/api/v1/status")
        assert json.loads(body) == {
            "service": "nightshift-api",
            "version": "0.0.0",
            "commit": "dev",
            "database": "ok",
            "schema_revision": newest_migration(),
        }
        assert (status, headers["x-content-type-options"]) == (200, "nosniff")
        # Without the Worker's signature, the API refuses the same request.
        assert request(API_PORT, "/api/v1/status")[0] == 401

        for path in ("/", "/any/page"):
            status, headers, body = request(SITE_PORT, path)
            assert (status, '<div id="root">' in body) == (200, True)
            assert "default-src 'none'" in headers["content-security-policy"]
            assert "strict-transport-security" in headers
        assert request(SITE_PORT, "/api/v1/runs")[0] == 404

        loopback = ("0100007F:", "00000000000000000000000001000000:")
        new = listeners() - listening
        assert new
        assert all(address.startswith(loopback) for address in new), new
        stop_and_check(command, marker, before, signal.SIGINT, log)
    assert not re.search(r"[0-9a-f]{64}", log.read_text()), "a key was printed"


def start_run(body: object, **headers: str) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", SITE_PORT, timeout=20)
    try:
        connection.request(
            "POST",
            "/api/v1/runs",
            json.dumps(body),
            {
                "Origin": f"http://127.0.0.1:{SITE_PORT}",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid.uuid4()),
                **headers,
            },
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_a_visitor_runs_an_investigation(tmp_path: Path) -> None:
    """From the page's request to the true answer, through every real service."""
    before, log = folders(), tmp_path / "log"
    with running("dev", log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or answers(*COMMANDS["dev"]), "the site"
        )
        assert command.poll() is None, log.read_text()
        listed = json.loads(request(SITE_PORT, "/api/v1/incidents")[2])
        assert listed["live"] == "open"
        assert "answer" not in json.dumps(listed)
        [incident] = listed["incidents"]

        wish = {"incident_id": incident["id"], "turnstile_token": "t1"}
        failed = {**wish, "turnstile_token": "fail"}
        assert start_run(failed)[1]["code"] == "challenge_failed"
        status, started = start_run(wish)
        assert status == 202, (started, log.read_text())
        assert start_run({**wish, "turnstile_token": "t2"})[1]["code"] == (
            "already_running"
        )

        path, after, kinds = f"/api/v1/runs/{started['id']}", 0, []
        deadline = time.monotonic() + 90
        while True:
            page = json.loads(request(SITE_PORT, f"{path}/events?after={after}")[2])
            for event in page["events"]:
                after = event["number"]
                kinds.append(event["event"]["kind"])
            run = json.loads(request(SITE_PORT, path)[2])
            if run["finished_at"] is None:
                assert run["answer"] is None
            elif page["state"] == "completed" and not page["more"]:
                break
            assert time.monotonic() < deadline, log.read_text()
            time.sleep(0.2)
        assert run["state"] == "completed"
        assert run["result"]["verification"] == "verified"
        assert run["answer"]["faults"][0]["component_id"] == "inventory"
        assert kinds[0] == "run_started"
        assert kinds.count("answer_checked") == 2

        # The finished run can be saved, exactly as a visitor saw it.
        site = f"http://127.0.0.1:{SITE_PORT}"
        with pytest.raises(export_run.ExportError, match="real site"):
            export_run.main([site, started["id"]])
        saved = tmp_path / "recorded"
        export_run.main([site, started["id"], "--folder", str(saved)])
        recorded = json.loads((saved / f"{started['id']}.json").read_text())
        assert recorded["mode"] == "recorded"
        assert recorded["run"] == run
        assert [event["event"]["kind"] for event in recorded["events"]] == kinds
        stop_and_check(command, marker, before, signal.SIGINT, log)
    # Both services wrote to one trace, and nobody wrote down any content.
    text = log.read_text()
    spans = [json.loads(x)["span"] for x in text.splitlines() if '"span"' in x]
    assert {span["service"] for span in spans} == {
        "nightshift-api", "nightshift-worker",
    }  # fmt: skip
    assert {span["trace_id"] for span in spans} == {started["id"][4:]}
    assert "Checkout success" not in text


def test_stops_cleanly_in_the_middle_of_a_run(tmp_path: Path) -> None:
    before, log = folders(), tmp_path / "log"
    with running("dev", log) as (command, marker):
        wait_for(
            lambda: command.poll() is not None or answers(*COMMANDS["dev"]), "the site"
        )
        status, started = start_run({"incident_id": "inc_0001", "turnstile_token": "t"})
        assert status == 202, log.read_text()
        path = f"/api/v1/runs/{started['id']}"
        wait_for(
            lambda: json.loads(request(SITE_PORT, path)[2])["state"] == "running",
            "the run",
        )
        stop_and_check(command, marker, before, signal.SIGINT, log)


def test_the_local_worker_never_gets_the_production_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checked without starting it, so a mistake here can't call the real API."""
    started: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "Popen", lambda command, **_: started.append(command)
    )
    dev.start_worker(Path("node"), "not a key")
    [command] = started
    values = [command[i + 1] for i, word in enumerate(command) if word == "--var"]
    assert values == [
        f"API_ORIGIN:http://127.0.0.1:{API_PORT}",
        "TURNSTILE_ORIGIN:http://127.0.0.1:8002",
    ]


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
