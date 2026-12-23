"""manifest.json: what a bundle holds (PRD section 5.5).

Every bundle must list all seven data files. A missing recovery.parquet would show
that an incident has no fix, and so no fault. That would leak the answer (LAB-13).
"""

from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from nightshift_core.components import SERVICES, ComponentId
from nightshift_core.model import (
    IncidentId,
    SchemaVersion,
    Sha256,
    StrictModel,
    UtcTime,
)

MAX_WINDOW = timedelta(hours=2)


class BundleFile(StrEnum):
    ALERT = "alert.json"
    METRICS = "metrics.parquet"
    LOGS = "logs.parquet"
    TRACES = "traces.parquet"
    CHANGES = "changes.parquet"
    K8S = "k8s.parquet"
    RECOVERY = "recovery.parquet"


class Window(StrictModel):
    """The recorded time before the reference fix. It never says when a fault began."""

    start: UtcTime
    end: UtcTime

    @model_validator(mode="after")
    def _has_a_sensible_length(self) -> Self:
        if not timedelta(0) < self.end - self.start <= MAX_WINDOW:
            raise ValueError("the window must be positive and at most two hours")
        return self


class FileEntry(StrictModel):
    sha256: Sha256
    size_bytes: Annotated[int, Field(ge=1)]


class Manifest(StrictModel):
    schema_version: SchemaVersion
    incident_id: IncidentId
    window: Window
    services: Annotated[tuple[ComponentId, ...], Field(min_length=1, max_length=7)]
    files: dict[BundleFile, FileEntry]

    @model_validator(mode="after")
    def _lists_each_item_once(self) -> Self:
        if not set(self.services) <= set(SERVICES):
            raise ValueError("services may only list the seven services")
        if len(set(self.services)) != len(self.services):
            raise ValueError("a service is listed twice")
        if set(self.files) != set(BundleFile):
            raise ValueError("files must list exactly the seven data files")
        return self
