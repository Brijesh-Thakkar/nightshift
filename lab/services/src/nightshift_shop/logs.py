"""Structured logs. Each line is one JSON object with a constant message.

Values never go into the message. They go into `fields`, and FIELDS says for each one
whether a client can influence it. log_templates.json is generated from the calls to
ShopLog and from FIELDS.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from typing import LiteralString, Protocol, TextIO

from opentelemetry import trace

MAX_TEXT = 256

type Value = str | int | float | bool | None


class Trust(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


# A field is untrusted if a client can influence it at all, even if it is validated.
FIELDS: dict[str, Trust] = {
    "attempt": Trust.TRUSTED,
    "cart_id": Trust.UNTRUSTED,
    "config_digest": Trust.TRUSTED,
    "count": Trust.TRUSTED,
    "delivery_note": Trust.UNTRUSTED,
    "dependency": Trust.TRUSTED,
    "duration_ms": Trust.TRUSTED,
    "error_type": Trust.TRUSTED,
    "flag": Trust.TRUSTED,
    "logger": Trust.TRUSTED,
    "message_id": Trust.TRUSTED,
    "method": Trust.TRUSTED,
    "new_value": Trust.TRUSTED,
    "old_value": Trust.TRUSTED,
    "order_id": Trust.TRUSTED,
    "product_id": Trust.UNTRUSTED,
    "reason": Trust.TRUSTED,
    "retry_in_ms": Trust.TRUSTED,
    "route": Trust.TRUSTED,
    "search_text": Trust.UNTRUSTED,
    "status": Trust.TRUSTED,
    "total_minor": Trust.TRUSTED,
    "user_agent": Trust.UNTRUSTED,
}

# Set for the length of one request, so every line logged during it has the ID.
current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


class Emitter(Protocol):
    """Sends a line to the telemetry backend as well."""

    def __call__(
        self, severity: str, event: str, message: str, fields: dict[str, Value]
    ) -> None: ...


class ShopLog:
    def __init__(
        self,
        service: str,
        version: str,
        stream: TextIO | None = None,
        emitter: Emitter | None = None,
    ) -> None:
        self.service = service
        self.version = version
        self.stream = stream or sys.stdout
        self.emitter = emitter

    def info(self, event: LiteralString, message: LiteralString, **f: Value) -> None:
        self._write("INFO", event, message, f)

    def warning(self, event: LiteralString, message: LiteralString, **f: Value) -> None:
        self._write("WARNING", event, message, f)

    def error(self, event: LiteralString, message: LiteralString, **f: Value) -> None:
        self._write("ERROR", event, message, f)

    def _write(
        self, severity: str, event: str, message: str, values: dict[str, Value]
    ) -> None:
        fields = {
            name: value[:MAX_TEXT] if isinstance(value, str) else value
            for name, value in values.items()
        }
        context = trace.get_current_span().get_span_context()
        line = {
            "time": datetime.now(UTC).isoformat(),
            "severity": severity,
            "service": self.service,
            "version": self.version,
            "trace_id": f"{context.trace_id:032x}" if context.is_valid else None,
            "span_id": f"{context.span_id:016x}" if context.is_valid else None,
            "request_id": current_request_id.get(),
            "event": event,
            "message": message,
            "fields": fields,
        }
        # One write per line, so lines from two threads can't mix.
        self.stream.write(json.dumps(line) + "\n")
        self.stream.flush()
        if self.emitter is not None:
            self.emitter(severity, event, message, fields)


class LibraryHandler(logging.Handler):
    """Report that a library logged something, without its text.

    That text is not constant. It can hold a database address or a client's input.
    """

    def __init__(self, log: ShopLog) -> None:
        super().__init__(logging.WARNING)
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        error = record.exc_info[0] if record.exc_info else None
        name = error.__name__ if error else None
        if record.levelno >= logging.ERROR:
            self.log.error(
                "library_error",
                "A library reported an error.",
                logger=record.name,
                error_type=name,
            )
        else:
            self.log.warning(
                "library_warning",
                "A library reported a warning.",
                logger=record.name,
                error_type=name,
            )


def capture_library_logs(log: ShopLog) -> None:
    logging.basicConfig(
        level=logging.WARNING, handlers=[LibraryHandler(log)], force=True
    )
    logging.captureWarnings(True)
