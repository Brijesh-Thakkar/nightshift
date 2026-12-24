"""One error format for every failure (SEC-16). It never says what went wrong inside."""

from enum import StrEnum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException


class ErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    UNAVAILABLE = "unavailable"
    RUNS_OFF = "runs_off"
    UNKNOWN_INCIDENT = "unknown_incident"
    CHALLENGE_FAILED = "challenge_failed"
    KEY_REUSED = "key_reused"
    ALREADY_RUNNING = "already_running"
    VISITOR_LIMIT = "visitor_limit"
    DAILY_LIMIT = "daily_limit"
    INTERNAL_ERROR = "internal_error"


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    code: ErrorCode
    message: str
    request_id: str


class ApiError(Exception):
    """An error with a message that is safe to show to the caller."""

    def __init__(self, status: int, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


HTTP_ERRORS = {
    404: (ErrorCode.NOT_FOUND, "Not found."),
    405: (ErrorCode.METHOD_NOT_ALLOWED, "Method not allowed."),
}


def error_response(
    status: int,
    code: ErrorCode,
    message: str,
    request_id: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(code=code, message=message, request_id=request_id)
    return JSONResponse(body.model_dump(mode="json"), status, headers=headers)


async def handle_api_error(request: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, ApiError):
        raise error
    return error_response(
        error.status, error.code, error.message, request.state.request_id
    )


async def handle_validation_error(request: Request, error: Exception) -> JSONResponse:
    # The details could repeat what the caller sent, so they are left out.
    return error_response(
        422, ErrorCode.INVALID_REQUEST, "Invalid request.", request.state.request_id
    )


async def handle_http_error(request: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, HTTPException):
        raise error
    status = error.status_code
    default = (ErrorCode.INVALID_REQUEST, "Invalid request.")
    if status >= 500:
        default = (ErrorCode.INTERNAL_ERROR, "Internal error.")
    code, message = HTTP_ERRORS.get(status, default)
    headers = dict(error.headers) if error.headers else None
    return error_response(status, code, message, request.state.request_id, headers)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(HTTPException, handle_http_error)
