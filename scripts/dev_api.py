"""Serve the API on 127.0.0.1:8000 with a throwaway Postgres (`make dev-api`)."""

import signal
import sys
from types import FrameType

import uvicorn
from api_database import create_api_database, migrate
from local_postgres import local_postgres
from pydantic import SecretStr

from nightshift_api.app import create_app
from nightshift_api.logs import configure_logging
from nightshift_api.settings import Environment, Settings

HOST = "127.0.0.1"
PORT = 8000
DATABASE = "nightshift"


def exit_on_signal(number: int, frame: FrameType | None) -> None:
    sys.exit(128 + number)


def ignore_signals() -> None:
    """A second Ctrl+C must not interrupt the cleanup."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


def main() -> None:
    # Without this, SIGTERM would end the process before the cleanup.
    signal.signal(signal.SIGTERM, exit_on_signal)
    configure_logging()
    with local_postgres() as server:
        try:
            create_api_database(server, DATABASE)
            migrate(server, DATABASE, "upgrade", "head")
            url = SecretStr(server.url("nightshift_api", DATABASE))
            app = create_app(Settings(environment=Environment.LOCAL, database_url=url))
            print(f"Serving on http://{HOST}:{PORT}. Press Ctrl+C to stop.", flush=True)
            uvicorn.run(
                app,
                host=HOST,
                port=PORT,
                log_config=None,
                access_log=False,
                server_header=False,
                proxy_headers=False,
            )
        finally:
            ignore_signals()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped. The database was deleted.")
