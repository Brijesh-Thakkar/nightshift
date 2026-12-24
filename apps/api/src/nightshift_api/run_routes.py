"""The public routes for incidents, runs and benchmarks (PRD section 10.1)."""

import logging
from functools import cache
from importlib.resources import files
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from opentelemetry.trace import Tracer

from nightshift_api import run_store
from nightshift_api.db import DatabaseUnavailableError
from nightshift_api.errors import ApiError, ErrorCode, ErrorResponse
from nightshift_api.policy import Policy, access
from nightshift_api.routes import DatabaseDependency, no_query_parameters
from nightshift_api.run_store import DamagedRow, Refusal
from nightshift_api.settings import Settings
from nightshift_api.task_queue import QueueUnavailable, TaskQueue
from nightshift_api.views import (
    Benchmarks,
    Incidents,
    Live,
    Run,
    RunEvents,
    StartedRun,
    StartRun,
)
from nightshift_runs import tracing
from nightshift_runs.logs import current_run_id

logger = logging.getLogger("nightshift_api")

# A path needs the pattern as a string, and FastAPI can't read it from the alias.
RunIdPath = Annotated[str, Path(pattern=r"^run_[0-9a-f]{32}$")]

FREE_TIER_NOTICE = (
    "A live run uses Google's free Gemini API. Google may use the text it gets to "
    "improve its products, and people may read it. All of it is synthetic: it comes "
    "from a made-up shop and holds nothing about you."
)

ERRORS: Final[dict[Refusal, tuple[int, ErrorCode, str]]] = {
    Refusal.SWITCHED_OFF: (503, ErrorCode.RUNS_OFF, "Live runs are off."),
    Refusal.UNKNOWN_INCIDENT: (
        404,
        ErrorCode.UNKNOWN_INCIDENT,
        "Choose an incident from the list.",
    ),
    Refusal.TOKEN_USED: (
        403,
        ErrorCode.CHALLENGE_FAILED,
        "The visitor check failed. Try again.",
    ),
    Refusal.KEY_REUSED: (
        409,
        ErrorCode.KEY_REUSED,
        "This key was used for another incident.",
    ),
    Refusal.ALREADY_RUNNING: (
        409,
        ErrorCode.ALREADY_RUNNING,
        "Your last run hasn't finished yet.",
    ),
    Refusal.VISITOR_LIMIT: (
        429,
        ErrorCode.VISITOR_LIMIT,
        "You can start three runs an hour.",
    ),
    Refusal.DAILY_LIMIT: (
        429,
        ErrorCode.DAILY_LIMIT,
        "Today's live runs are used up. Watch a recorded one.",
    ),
}


def refused(refusal: Refusal) -> ApiError:
    return ApiError(*ERRORS[refusal])


def failures(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {status: {"model": ErrorResponse} for status in statuses}


def not_available() -> ApiError:
    return ApiError(503, ErrorCode.UNAVAILABLE, "Not available now. Try again.")


run_router = APIRouter(prefix="/api/v1")


@run_router.get(
    "/incidents",
    dependencies=[access(Policy.PUBLIC), Depends(no_query_parameters)],
    responses=failures(503),
)
async def list_incidents(request: Request, database: DatabaseDependency) -> Incidents:
    """List the incidents that can be investigated, without their answers."""
    settings: Settings = request.app.state.settings
    limit = settings.llm_requests_per_day
    try:
        async with database.work() as connection:
            if request.app.state.cleaning.is_due():
                await run_store.delete_expired(connection)
            return Incidents(
                live=Live.OFF
                if request.app.state.task_queue is None
                else await run_store.live_state(connection, limit),
                notice=FREE_TIER_NOTICE if settings.llm_free_tier else None,
                incidents=await run_store.read_incidents(connection),
            )
    except (DatabaseUnavailableError, DamagedRow) as error:
        raise hidden(error) from None


@run_router.post(
    "/runs",
    status_code=202,
    dependencies=[access(Policy.PUBLIC), Depends(no_query_parameters)],
    responses=failures(400, 403, 404, 409, 429, 503),
)
async def start_run(
    request: Request, database: DatabaseDependency, body: StartRun
) -> StartedRun:
    """Start an investigation. The same key again gives the same run."""
    queue: TaskQueue | None = request.app.state.task_queue
    settings: Settings = request.app.state.settings
    if queue is None:
        raise refused(Refusal.SWITCHED_OFF)
    try:
        async with database.work() as connection:
            started = await run_store.start(
                connection,
                body,
                settings.edge_keys()[0],
                settings.llm_requests_per_day,
            )
        if isinstance(started, Refusal):
            logger.info("run refused", extra={"reason": started.value})
            raise refused(started)
        # Stays set for the last log line of this request too.
        current_run_id.set(started.run_id)
        if started.waiting:
            await _queue_it(request, database, queue, started.run_id, body.incident_id)
    except DatabaseUnavailableError:
        raise not_available() from None
    return StartedRun(id=started.run_id)


async def _queue_it(
    request: Request,
    database: DatabaseDependency,
    queue: TaskQueue,
    run_id: str,
    incident_id: str,
) -> None:
    tracer: Tracer = request.app.state.tracer
    with tracer.start_as_current_span(
        "queue run",
        tracing.run_context(run_id),
        attributes={tracing.INCIDENT: incident_id},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            await queue.add(run_id)
        except QueueUnavailable as error:
            span.set_attribute(tracing.OK, value=False)
            logger.error("queue unavailable", extra={"reason": str(error)})
            async with database.work() as connection:
                await run_store.not_started(connection, run_id)
            raise not_available() from None
        span.set_attribute(tracing.OK, value=True)


@run_router.get(
    "/runs/{run_id}",
    dependencies=[access(Policy.PUBLIC), Depends(no_query_parameters)],
    responses=failures(404, 503),
)
async def get_run(database: DatabaseDependency, run_id: RunIdPath) -> Run:
    """Show a run. The true answer comes only once it has finished."""
    try:
        async with database.work() as connection:
            run = await run_store.read_run(connection, run_id)
    except (DatabaseUnavailableError, DamagedRow) as error:
        raise hidden(error) from None
    if run is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Not found.")
    return run


async def only_after(request: Request) -> None:
    if [name for name, _ in request.query_params.multi_items()] not in ([], ["after"]):
        raise RequestValidationError([])


@run_router.get(
    "/runs/{run_id}/events",
    dependencies=[access(Policy.PUBLIC), Depends(only_after)],
    responses=failures(404, 503),
)
async def get_events(
    database: DatabaseDependency,
    run_id: RunIdPath,
    after: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> RunEvents:
    """List what happened after an event number."""
    try:
        async with database.work() as connection:
            events = await run_store.read_events(connection, run_id, after)
    except (DatabaseUnavailableError, DamagedRow) as error:
        raise hidden(error) from None
    if events is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Not found.")
    return events


def hidden(error: Exception) -> ApiError:
    if isinstance(error, DamagedRow):
        logger.error("damaged row", extra={"reason": str(error)})
        return ApiError(500, ErrorCode.INTERNAL_ERROR, "Internal error.")
    return not_available()


@cache
def committed_benchmarks() -> bytes:
    """Read the file that `make benchmarks` builds, and check it once."""
    content = files("nightshift_api").joinpath("benchmarks.json").read_bytes()
    return Benchmarks.model_validate_json(content).model_dump_json().encode()


@run_router.get(
    "/benchmarks",
    dependencies=[access(Policy.PUBLIC), Depends(no_query_parameters)],
    response_model=Benchmarks,
)
async def list_benchmarks() -> Response:
    """Show the evaluation results that are committed in the repository."""
    return Response(committed_benchmarks(), media_type="application/json")
