"""alert.json: what fired. This is where every investigation starts."""

from enum import StrEnum

from nightshift_core.components import ComponentId
from nightshift_core.model import (
    IncidentId,
    SchemaVersion,
    StrictModel,
    Text,
    UtcTime,
)


class Objective(StrEnum):
    """The service-level objectives from LAB-06."""

    CHECKOUT_SUCCESS = "checkout_success"
    GATEWAY_P95_LATENCY = "gateway_p95_latency"


class Alert(StrictModel):
    """`observed` and `target` are in percent for success, and in ms for latency."""

    schema_version: SchemaVersion
    incident_id: IncidentId
    objective: Objective
    service: ComponentId
    fired_at: UtcTime
    observed: float
    target: float
    summary: Text
