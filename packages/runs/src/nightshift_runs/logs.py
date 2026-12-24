"""Structured logs (OPS-02). Only named safe fields are written."""

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime

FIELDS = (
    "method", "route", "status", "duration_ms", "error_type", "error_at",
    "reason", "state", "attempt", "span",
)  # fmt: skip


# Set for the length of one request, so every line logged during it has the ID.
current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
# Set while a service works on one run. The ID is random and says nothing by itself.
current_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)


class JsonFormatter(logging.Formatter):
    """Write one JSON object per line.

    `record.msg` is the message before its arguments are filled in. Arguments and
    exception text can hold a URL or a secret, so both are left out. A library that
    builds the value into its first line can still leak it.
    """

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": event(record.msg),
        }
        request_id = current_request_id.get()
        if request_id is not None:
            line["request_id"] = request_id
        run_id = current_run_id.get()
        if run_id is not None:
            line["run_id"] = run_id
        if record.exc_info and record.exc_info[0]:
            line["error_type"] = record.exc_info[0].__name__
        for name in FIELDS:
            if hasattr(record, name):
                line[name] = getattr(record, name)
        return json.dumps(line)


def event(message: object) -> str:
    """Keep only the first line, because uvicorn logs a whole traceback as one text."""
    if not isinstance(message, str):
        return type(message).__name__
    return message.partition("\n")[0]


def configure_logging() -> None:
    """Send every log record, from any library, through JsonFormatter."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    for name in ("nightshift_api", "nightshift_runs", "nightshift_worker"):
        logging.getLogger(name).setLevel(logging.INFO)
