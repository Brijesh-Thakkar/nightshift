"""Serve the API on 127.0.0.1:8000 with a throwaway Postgres (`make dev-api`)."""

import secrets
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType
from typing import NoReturn

import uvicorn
from api_database import create_api_database, migrate
from fastapi import FastAPI
from local_postgres import (
    STOP_SIGNALS,
    LocalPostgres,
    local_postgres,
    remove_leftovers,
)
from pydantic import SecretStr

from nightshift_api.app import create_app
from nightshift_api.settings import Environment, Settings
from nightshift_api.task_queue import TaskQueue
from nightshift_runs.logs import configure_logging

HOST = "127.0.0.1"
PORT = 8000
DATABASE = "nightshift"


def exit_on_signal(number: int, frame: FrameType | None) -> NoReturn:
    """Unwind once. `make` and `uv` can each pass on the same signal."""
    for name in STOP_SIGNALS:
        signal.signal(name, signal.SIG_IGN)
    sys.exit(128 + number)


def stop_on_signals() -> None:
    for name in STOP_SIGNALS:
        signal.signal(name, exit_on_signal)


def report_leftovers() -> None:
    for folder in remove_leftovers():
        print(f"Removed a leftover database folder: {folder}", flush=True)


def serve(app: FastAPI) -> None:
    config = uvicorn.Config(
        app,
        host=HOST,
        port=PORT,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    # uvicorn handles only SIGINT and SIGTERM itself.
    signal.signal(signal.SIGHUP, server.handle_exit)
    server.run()
    if not server.started:
        raise RuntimeError(f"the API could not start on {HOST}:{PORT}")


@contextmanager
def local_api(
    key: str, make_queue: Callable[[LocalPostgres, str], TaskQueue] | None = None
) -> Iterator[FastAPI]:
    """Build the API on a new database, which is deleted at the end."""
    with local_postgres() as server:
        create_api_database(server, DATABASE)
        migrate(server, DATABASE, "upgrade", "head")
        settings = Settings(
            environment=Environment.LOCAL,
            database_url=SecretStr(server.url("nightshift_api", DATABASE)),
            edge_hmac_key=SecretStr(key),
        )
        queue = make_queue(server, DATABASE) if make_queue else None
        yield create_app(settings, queue)


def main() -> None:
    stop_on_signals()
    configure_logging()
    report_leftovers()
    # Nobody knows this key, so only /healthz answers. `make dev` runs the whole site.
    with local_api(secrets.token_hex(32)) as app:
        print(f"API on http://{HOST}:{PORT}. Press Ctrl+C to stop.", flush=True)
        serve(app)


if __name__ == "__main__":
    main()
