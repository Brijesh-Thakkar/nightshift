"""Health and status routes."""

from importlib.metadata import version
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from nightshift_api.db import Database, DatabaseUnavailableError
from nightshift_api.errors import ApiError, ErrorCode, ErrorResponse
from nightshift_api.policy import Policy, access
from nightshift_api.settings import COMMIT_PATTERN

SERVICE: Final = "nightshift-api"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class HealthResponse(StrictModel):
    status: Literal["ok"]


class StatusResponse(StrictModel):
    service: Literal["nightshift-api"]
    version: str
    commit: Annotated[str, Field(pattern=COMMIT_PATTERN)]
    database: Literal["ok", "unavailable"]
    schema_revision: str | None


async def no_query_parameters(request: Request) -> None:
    """Refuse any query parameter. These routes take none (SEC-11)."""
    if request.query_params:
        raise RequestValidationError([])


async def get_database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDependency = Annotated[Database, Depends(get_database)]

router = APIRouter()


# Cloud Run keeps some paths that end in "z" for itself, so requests from outside use
# /health. https://docs.cloud.google.com/run/docs/known-issues
@router.get(
    "/health",
    dependencies=[access(Policy.PLATFORM), Depends(no_query_parameters)],
)
@router.get(
    "/healthz",
    dependencies=[access(Policy.PLATFORM), Depends(no_query_parameters)],
)
async def healthz() -> HealthResponse:
    """Say that the process runs. It doesn't look at the database."""
    return HealthResponse(status="ok")


@router.get(
    "/readyz",
    dependencies=[access(Policy.PLATFORM), Depends(no_query_parameters)],
    responses={503: {"model": ErrorResponse}},
)
async def readyz(database: DatabaseDependency) -> HealthResponse:
    """Say that the service can use its database."""
    try:
        await database.read_schema_revision()
    except DatabaseUnavailableError:
        raise ApiError(503, ErrorCode.UNAVAILABLE, "Not ready.") from None
    return HealthResponse(status="ok")


@router.get(
    "/api/v1/status",
    dependencies=[access(Policy.PUBLIC), Depends(no_query_parameters)],
)
async def status(request: Request, database: DatabaseDependency) -> StatusResponse:
    """Describe the service. A database failure is shown without the reason."""
    revision: str | None
    try:
        revision = await database.read_schema_revision()
    except DatabaseUnavailableError:
        revision = None
    return StatusResponse(
        service=SERVICE,
        version=version(SERVICE),
        commit=request.app.state.git_commit,
        database="ok" if revision else "unavailable",
        schema_revision=revision,
    )
