"""The private service that Cloud Tasks calls. It has one task route and a health check.

It is no FastAPI app on purpose: it holds the LLM key, so it has as little as possible
that could be reached.
"""

import logging
from contextvars import copy_context
from uuid import uuid4

from anyio import to_thread
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from nightshift_core.model import StrictModel
from nightshift_runs.events import RunId
from nightshift_runs.logs import current_request_id
from nightshift_worker.google_token import (
    Certificates,
    CertificatesUnavailable,
    GoogleCertificates,
    TokenRefused,
    check_token,
)
from nightshift_worker.investigation import MakeGateway, gateway_from_environment
from nightshift_worker.settings import Settings
from nightshift_worker.supervisor import Outcome, run_task

logger = logging.getLogger("nightshift_worker")

MAX_BODY = 1024


class Task(StrictModel):
    run_id: RunId


def create_app(
    settings: Settings,
    make_gateway: MakeGateway = gateway_from_environment,
    certificates: Certificates | None = None,
) -> Starlette:
    known = certificates or GoogleCertificates()

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def run(request: Request) -> JSONResponse:
        current_request_id.set(uuid4().hex)
        try:
            await to_thread.run_sync(
                lambda: check_token(
                    request.headers.get("Authorization"),
                    audience=settings.task_audience,
                    account=settings.task_account,
                    certificates=known,
                )
            )
        except TokenRefused as error:
            logger.warning("task refused", extra={"reason": str(error)})
            return JSONResponse({"status": "refused"}, 401)
        except CertificatesUnavailable:
            logger.error("no certificates")
            return JSONResponse({"status": "try_again"}, 503)
        task = await _read_task(request)
        if task is None:
            logger.error("task unreadable")
            return JSONResponse({"status": "refused"}, 422)
        # The thread gets a copy of this context, so its logs have the request ID.
        context = copy_context()
        try:
            outcome = await to_thread.run_sync(
                lambda: context.run(run_task, settings, make_gateway, task.run_id)
            )
        except Exception as error:
            logger.error("task failed", extra={"error_type": type(error).__name__})
            return JSONResponse({"status": "try_again"}, 500)
        # Any status but 2xx makes the queue deliver the task again.
        status = 200 if outcome is Outcome.DONE else 503
        return JSONResponse({"status": outcome.value}, status)

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/internal/tasks/run", run, methods=["POST"]),
        ]
    )


async def _read_task(request: Request) -> Task | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    try:
        return Task.model_validate_json(bytes(body))
    except ValidationError:
        return None
