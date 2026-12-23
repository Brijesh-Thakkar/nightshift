"""What every service is built from: logs, telemetry, flags, clients and shutdown."""

import asyncio
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TextIO

import httpx
from fastapi import APIRouter, FastAPI
from redis.asyncio import Redis

from nightshift_shop.errors import unavailable
from nightshift_shop.flags import FlagStore
from nightshift_shop.logs import ShopLog
from nightshift_shop.settings import ServiceSettings, config_digest
from nightshift_shop.telemetry import Metrics, Telemetry
from nightshift_shop.upstream import Upstream
from nightshift_shop.web import (
    RequestMiddleware,
    TracingMiddleware,
    install_error_handlers,
)

READY_TIMEOUT_S = 1.0
# Longer than the 5 seconds after which httpx drops an idle connection, so a request is
# never sent on a connection that the server is closing.
KEEP_ALIVE_S = 30

type Check = Callable[[], Awaitable[object]]
type Task = Callable[[], Awaitable[None]]


@dataclass
class Parts:
    """Replacements for what a service would otherwise create itself."""

    # Called once for each client, because tracing a client changes its transport.
    transport: Callable[[], httpx.AsyncBaseTransport] | None = None
    redis: Callable[[], Redis] | None = None
    telemetry: Telemetry | None = None
    stream: TextIO | None = None


class Runtime:
    def __init__(
        self,
        name: str,
        settings: ServiceSettings,
        parts: Parts | None = None,
        *,
        public: bool = False,
    ) -> None:
        self.name = name
        self.settings = settings
        self.parts = parts or Parts()
        # The public service trusts no header, and is the only one to pass refusals on.
        self.public = public
        self._owns_telemetry = self.parts.telemetry is None
        endpoint = settings.otlp_endpoint
        self.telemetry = self.parts.telemetry or Telemetry.for_endpoint(
            name,
            settings.version,
            str(endpoint) if endpoint else None,
            settings.metric_interval_s,
        )
        self.metrics = Metrics(self.telemetry.meter)
        self.log = ShopLog(
            name, settings.version, self.parts.stream, self.telemetry.emit_log
        )
        self.flags = FlagStore(settings.flags_file, self.log)
        # What this service can't work without. A failing check makes it not ready.
        self.checks: dict[str, Check] = {}
        self.on_start: list[Check] = []
        self.on_stop: list[Check] = []
        self._tasks: list[Task] = [self._watch_flags]
        self.stop_process: Callable[[], object] = lambda: os.kill(
            os.getpid(), signal.SIGTERM
        )

    def upstream(self, server: str, url: str, timeout: float) -> Upstream:
        client = httpx.AsyncClient(
            base_url=url,
            transport=self.parts.transport() if self.parts.transport else None,
            timeout=timeout,
            follow_redirects=False,
            # Proxy settings in the environment must not redirect internal calls.
            trust_env=False,
        )
        self.telemetry.instrument_http(client)
        self.on_stop.append(client.aclose)
        return Upstream(
            server,
            client,
            timeout,
            self.settings.upstream_attempts,
            self.log,
            self.metrics.call_duration,
        )

    def background(self, task: Task) -> None:
        """Run a task until the service stops. If it ends early, the service stops."""
        self._tasks.append(task)

    async def _watch_flags(self) -> None:
        await self.flags.watch(self.settings.flags_interval_s)

    def app(self, router: APIRouter) -> FastAPI:
        app = FastAPI(
            lifespan=self._lifespan,
            openapi_url=None,
            docs_url=None,
            redoc_url=None,
            redirect_slashes=False,
            # Its own telemetry would record exception messages and stack traces.
            telemetry={
                "tracing": False,
                "metrics": False,
                "logs": False,
                "operation_spans": False,
                "auto_configure": False,
            },
        )
        app.include_router(router)
        app.add_api_route("/live", self._live, methods=["GET"])
        app.add_api_route("/ready", self._ready, methods=["GET"])
        install_error_handlers(app, public=self.public)
        # The last one added runs first.
        app.add_middleware(RequestMiddleware, runtime=self)
        app.add_middleware(TracingMiddleware, runtime=self)
        return app

    async def _live(self) -> dict[str, str]:
        return {"status": "live"}

    async def _ready(self) -> dict[str, str]:
        for name, check in self.checks.items():
            try:
                async with asyncio.timeout(READY_TIMEOUT_S):
                    await check()
            except Exception as error:
                self.log.warning(
                    "not_ready",
                    "The service is not ready.",
                    dependency=name,
                    error_type=type(error).__name__,
                )
                raise unavailable() from None
        return {"status": "ready"}

    @asynccontextmanager
    async def _lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        self.log.info(
            "service_started",
            "The service started.",
            config_digest=config_digest(self.settings),
        )
        self.flags.refresh()
        for start in self.on_start:
            await start()
        tasks = [asyncio.ensure_future(task()) for task in self._tasks]
        for running in tasks:
            running.add_done_callback(self._ended)
        try:
            yield
        finally:
            for running in tasks:
                running.remove_done_callback(self._ended)
                running.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.log.info("service_stopped", "The service stopped.")
            await self.close()

    def _ended(self, task: asyncio.Future[None]) -> None:
        error = None if task.cancelled() else task.exception()
        self.log.error(
            "background_task_ended",
            "A background task ended, so the service will stop.",
            error_type=type(error).__name__ if error else None,
        )
        self.stop_process()

    async def close(self) -> None:
        for stop in reversed(self.on_stop):
            await stop()
        if self._owns_telemetry:
            await asyncio.to_thread(self.telemetry.shutdown)
