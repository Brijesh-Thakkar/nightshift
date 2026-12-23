"""Serves one service over HTTP until it is told to stop."""

import signal
import sys
from types import FrameType
from typing import NoReturn

import uvicorn
from fastapi import FastAPI

from nightshift_shop.runtime import KEEP_ALIVE_S
from nightshift_shop.settings import ServiceSettings

MAX_HEADER_BYTES = 16_384
# Longer than the slowest order, so a request that is running can finish.
STOP_TIMEOUT_S = 10


def leave(number: int, frame: FrameType | None) -> NoReturn:
    """Being asked to stop is not an error, so the exit code is 0."""
    sys.exit(0)


def serve(app: FastAPI, settings: ServiceSettings) -> None:
    # The server uses its own handlers while it runs, and then passes the signal on.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, leave)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            http="h11",
            ws="none",
            log_config=None,
            access_log=False,
            server_header=False,
            proxy_headers=False,
            h11_max_incomplete_event_size=MAX_HEADER_BYTES,
            timeout_keep_alive=KEEP_ALIVE_S,
            timeout_graceful_shutdown=STOP_TIMEOUT_S,
        )
    )
    server.run()
    if not server.started:
        sys.exit(1)
