"""Build the API."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import FastAPI

from nightshift_api.db import Database
from nightshift_api.edge_auth import EdgeAuthMiddleware
from nightshift_api.errors import ErrorResponse, install_error_handlers
from nightshift_api.middleware import RequestMiddleware
from nightshift_api.policy import declared_routes
from nightshift_api.routes import SERVICE, router
from nightshift_api.run_routes import run_router
from nightshift_api.run_store import Cleaning
from nightshift_api.settings import Settings, load_settings
from nightshift_api.task_queue import CloudTasks, TaskQueue
from nightshift_runs.tracing import make_tracer


def cloud_tasks(settings: Settings) -> TaskQueue | None:
    if settings.task_queue and settings.worker_url and settings.task_account:
        return CloudTasks(
            settings.task_queue, settings.worker_url, settings.task_account
        )
    return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Checked again here, so a route added after create_app() is caught too.
    declared_routes(app)
    try:
        yield
    finally:
        await app.state.database.dispose()


def create_app(
    settings: Settings | None = None, task_queue: TaskQueue | None = None
) -> FastAPI:
    """Build the app. It raises if a setting is unsafe or a route has no policy.

    `task_queue` replaces Cloud Tasks in tests and in `make dev`.
    """
    settings = settings or load_settings()
    app = FastAPI(
        title="NightShift API",
        version=version(SERVICE),
        lifespan=lifespan,
        # No interactive docs and no schema route. openapi.json is a committed file.
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        # FastAPI's own telemetry records exception messages and stack traces, and
        # an environment variable can turn on sending them to another host (SEC-17).
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
        responses={
            422: {"model": ErrorResponse, "description": "Invalid request"},
            500: {"model": ErrorResponse, "description": "Internal error"},
        },
    )
    app.state.database = Database(settings.database_url)
    app.state.git_commit = settings.git_commit
    app.state.edge_key = settings.edge_keys()[0]
    app.state.task_queue = task_queue or cloud_tasks(settings)
    app.state.cleaning = Cleaning()
    app.state.tracer = make_tracer(SERVICE)
    # The last one added runs first, so a refusal still gets a request ID and a log.
    app.add_middleware(EdgeAuthMiddleware, keys=settings.edge_keys())
    app.add_middleware(RequestMiddleware)
    install_error_handlers(app)
    app.include_router(router)
    app.include_router(run_router)
    declared_routes(app)
    return app
