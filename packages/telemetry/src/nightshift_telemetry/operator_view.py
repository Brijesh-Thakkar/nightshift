"""Raw values for the operator's screen, never for the model (PRD 6.5, step 5).

packages/agent and apps/worker can't import this module. `make imports` checks it.
"""

from collections.abc import Iterator

from nightshift_core.model import StrictModel
from nightshift_telemetry.backend import TelemetryBackend
from nightshift_telemetry.redaction import redact
from nightshift_telemetry.sanitizer import (
    DIGITS,
    PLACEHOLDER,
    Sanitizer,
    read_settings,
)


class RawValue(StrictModel):
    """Show `text` as plain text, marked as untrusted. Secrets are already cut out."""

    placeholder: str
    text: str
    untrusted: bool = True


def raw_value(backend: TelemetryBackend, placeholder: str) -> RawValue | None:
    """Find the value behind a placeholder, or None if this incident has none."""
    if not PLACEHOLDER.fullmatch(placeholder):
        return None
    prefix = placeholder[: -DIGITS - 1]
    sanitizer = Sanitizer(backend.alert.incident_id)
    for text in set(_texts(backend)):
        if sanitizer.placeholder(prefix, text) == placeholder:
            return RawValue(placeholder=placeholder, text=redact(text))
    return None


def _texts(backend: TelemetryBackend) -> Iterator[str]:
    """Return every raw text that the sanitizer could have replaced."""
    for series in backend.metric_series():
        yield series.metric
        yield from (value for _, value in series.labels)
    for log in backend.logs():
        yield from (log.severity, log.trace_id or "")
        yield from (value for value in log.fields.values() if value is not None)
    for span in backend.spans():
        yield from (span.trace_id, span.span_id, span.parent_id or "")
        yield from (span.operation, span.status)
        yield from (value for value in span.attributes.values() if value is not None)
    for change in backend.changes():
        yield from (change.kind, change.target, change.actor_role, change.summary)
        yield change.diff_ref or ""
        for setting in read_settings(change.summary)[0]:
            yield from setting
    for event in backend.pod_events():
        yield from (event.pod, event.kind, event.reason)
