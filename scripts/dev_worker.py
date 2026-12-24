"""The agent worker, the task queue and Turnstile for `make dev`.

The worker is the real one. It gets a made-up incident and a scripted model from tests/,
which the Makefile puts on the path. Nothing here is part of an image.
"""

import json
import logging
import multiprocessing
import queue
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx2
import uvicorn
import worker_script
from local_postgres import CACHE, LocalPostgres
from pydantic import SecretStr
from run_rows import add_incident, set_switch
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp
from worker_script import ACCOUNT, AUDIENCE, StandInGoogle

from nightshift_api.task_queue import TaskQueue
from nightshift_runs.service_settings import Environment
from nightshift_worker.app import create_app
from nightshift_worker.settings import Settings

HOST = "127.0.0.1"
WORKER_PORT = 8001
CHALLENGE_PORT = 8002
TRIES = 3
RETRY_S = 5.0
logger = logging.getLogger("nightshift_worker")


class LocalQueue:
    """Does what Cloud Tasks does: one task at a time, signed, with a few tries."""

    def __init__(self, google: StandInGoogle) -> None:
        self._google = google
        self._waiting: queue.Queue[str | None] = queue.Queue()
        self._seen: set[str] = set()
        self._stopping = threading.Event()
        threading.Thread(target=self._work, daemon=True).start()

    async def add(self, run_id: str) -> None:
        if run_id not in self._seen:
            self._seen.add(run_id)
            self._waiting.put(run_id)

    def stop(self) -> None:
        self._stopping.set()
        self._waiting.put(None)

    def _work(self) -> None:
        while (run_id := self._waiting.get()) is not None:
            for _ in range(TRIES):
                if self._stopping.is_set() or self._deliver(run_id):
                    break
                self._stopping.wait(RETRY_S)

    def _deliver(self, run_id: str) -> bool:
        try:
            answer = httpx2.post(
                f"http://{HOST}:{WORKER_PORT}/internal/tasks/run",
                headers={"Authorization": f"Bearer {self._google.token()}"},
                json={"run_id": run_id},
                timeout=600,
                trust_env=False,
            )
        except httpx2.HTTPError:
            return False
        return answer.status_code == 200


class LocalWorker:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._google = StandInGoogle()
        self._servers: list[uvicorn.Server] = []
        self._queue: LocalQueue | None = None

    def open(self, server: LocalPostgres, database: str) -> TaskQueue:
        """Start everything once the database is there."""
        bundle, pins = worker_script.write_incident(self._folder)
        for incident_id, manifest_sha256 in pins.items():
            add_incident(server, database, incident_id, manifest_sha256=manifest_sha256)
        set_switch(server, database, on=True)
        settings = Settings(
            environment=Environment.LOCAL,
            database_url=SecretStr(server.url("nightshift_worker", database)),
            task_audience=AUDIENCE,
            task_account=ACCOUNT,
            bundle_folder=bundle.parent,
            pins_file=worker_script.write_pins(self._folder / "pins.json", pins),
        )
        worker = create_app(settings, worker_script.slow, self._google.certificates)
        self._serve(worker, WORKER_PORT)
        self._serve(turnstile(), CHALLENGE_PORT)
        self._queue = LocalQueue(self._google)
        return self._queue

    def _serve(self, app: ASGIApp, port: int) -> None:
        config = uvicorn.Config(
            app, host=HOST, port=port, log_config=None, access_log=False,
            timeout_graceful_shutdown=1,
        )  # fmt: skip
        server = uvicorn.Server(config)
        threading.Thread(target=server.run, daemon=True).start()
        self._servers.append(server)
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError(f"nothing could start on {HOST}:{port}")
            time.sleep(0.02)

    def close(self) -> None:
        if self._queue is not None:
            self._queue.stop()
        for server in self._servers:
            server.should_exit = True
        for child in multiprocessing.active_children():
            child.kill()
            child.join()


def turnstile() -> Starlette:
    """Every visitor passes, except one with the token "fail"."""

    async def verify(request: Request) -> JSONResponse:
        passed = json.loads(await request.body()).get("response") != "fail"
        return JSONResponse(
            {"success": passed, "hostname": HOST, "action": "start_run"}
        )

    return Starlette(
        routes=[Route("/turnstile/v0/siteverify", verify, methods=["POST"])]
    )


@contextmanager
def local_worker() -> Iterator[LocalWorker]:
    CACHE.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dev-", dir=CACHE.parent) as folder:
        worker = LocalWorker(Path(folder))
        try:
            yield worker
        finally:
            worker.close()
