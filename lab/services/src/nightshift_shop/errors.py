"""One error format for every failure. It never says what went wrong inside."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse


class ErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    CONFLICT = "conflict"
    TOO_LARGE = "too_large"
    TOO_SLOW = "too_slow"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    INTERNAL_ERROR = "internal_error"
    CART_EMPTY = "cart_empty"
    CART_FULL = "cart_full"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN_PRODUCT = "unknown_product"
    PAYMENT_DECLINED = "payment_declined"
    ORDER_IN_PROGRESS = "order_in_progress"
    KEY_REUSED = "key_reused"
    RESERVATION_CLOSED = "reservation_closed"


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: ErrorCode
    message: str
    request_id: str


class ServiceError(Exception):
    """An error with a message that is safe to show to the caller."""

    def __init__(self, status: int, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def unavailable() -> ServiceError:
    return ServiceError(
        503, ErrorCode.UNAVAILABLE, "The service is unavailable. Try again later."
    )


def error_response(
    status: int, code: ErrorCode, message: str, request_id: str
) -> JSONResponse:
    body = ErrorBody(code=code, message=message, request_id=request_id)
    return JSONResponse(body.model_dump(mode="json"), status)
