"""Run the whole site (`make dev`): Postgres, the API, the edge and the agent worker.

A visitor can start a run of a made-up incident. A script answers instead of a model,
and two stand-ins take the place of Google and Turnstile, so nothing leaves the machine.
"""

import importlib.util
import os
import secrets
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dev_api import (
    HOST,
    PORT,
    local_api,
    report_leftovers,
    serve,
    stop_on_signals,
)
from dev_worker import CHALLENGE_PORT, local_worker
from local_postgres import ROOT, signals_held

from nightshift_runs.logs import configure_logging

EDGE = ROOT / "apps" / "edge"
WRANGLER = ROOT / "node_modules" / "wrangler" / "bin" / "wrangler.js"
SITE_PORT = 8787
STOP_TIMEOUT_S = 10.0


def find_node() -> Path:
    spec = importlib.util.find_spec("nodejs_wheel")
    if spec is None or spec.origin is None or not WRANGLER.is_file():
        raise RuntimeError("Node or wrangler is missing. Run 'make setup'.")
    return Path(spec.origin).parent / "bin" / "node"


@contextmanager
def edge_worker(key: str) -> Iterator[None]:
    """Run the Worker in its own process group, and stop that whole group."""
    if "WRANGLER_LOG_PATH" not in os.environ:
        raise RuntimeError("Use 'make dev'. It keeps wrangler's files in .cache.")
    for name in (".dev.vars", ".env"):
        if (EDGE / name).exists():
            # wrangler would use the key in that file, and the API would refuse it.
            raise RuntimeError(f"Move apps/edge/{name} away: this makes its own key.")
    worker: subprocess.Popen[bytes] | None = None
    stopping = threading.Event()
    try:
        with signals_held():
            worker = start_worker(find_node(), key)
        threading.Thread(target=watch, args=(worker, stopping), daemon=True).start()
        yield
    finally:
        stopping.set()
        if worker is not None:
            stop_group(worker)


def start_worker(node: Path, key: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603  (locked programs, no shell)
        [
            str(node), str(WRANGLER), "dev",
            "--ip", HOST, "--port", str(SITE_PORT),
            "--inspector-ip", HOST, "--inspector-port", "0",
            "--var", f"API_ORIGIN:http://{HOST}:{PORT}",
            "--var", f"TURNSTILE_ORIGIN:http://{HOST}:{CHALLENGE_PORT}",
            "--show-interactive-dev-session=false",
            "--log-level", "warn",
        ],
        cwd=EDGE,
        stdin=subprocess.DEVNULL,
        # The environment, unlike an argument, is hidden from other users.
        env={
            **os.environ,
            "EDGE_HMAC_KEY": key,
            "TURNSTILE_SECRET_KEY": "local",
        },
        start_new_session=True,
    )  # fmt: skip


def watch(worker: subprocess.Popen[bytes], stopping: threading.Event) -> None:
    """Stop everything if the Worker ends by itself."""
    code = worker.wait()
    if not stopping.is_set():
        print(f"The Worker stopped with code {code}.", flush=True)
        os.kill(os.getpid(), signal.SIGTERM)


def stop_group(worker: subprocess.Popen[bytes]) -> None:
    """Stop wrangler and the programs it started, by force if they are slow."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + STOP_TIMEOUT_S
        try:
            os.killpg(worker.pid, number)
            while time.monotonic() < deadline:
                worker.poll()  # Collects the ended process, which ends the group.
                os.killpg(worker.pid, 0)
                time.sleep(0.05)
        except ProcessLookupError:
            return


def main() -> None:
    stop_on_signals()
    configure_logging()
    report_leftovers()
    key = secrets.token_hex(32)
    with (
        local_worker() as worker,
        local_api(key, worker.open) as app,
        edge_worker(key),
    ):
        print(f"Site on http://{HOST}:{SITE_PORT}. Press Ctrl+C to stop.", flush=True)
        serve(app)


if __name__ == "__main__":
    main()
