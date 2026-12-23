"""Load telemetry_schema.yaml and the shop's log templates, and check both.

The field-level marking follows AIOpsShield, from "When AIOps Become AI Oops"
(https://arxiv.org/abs/2508.06394, section 5.1). That paper finds the untrusted fields
by fuzzing and trusts all others. Here it is the other way round: a field that nobody
listed is untrusted.
"""

import json
import re
from enum import StrEnum
from functools import cached_property
from importlib.resources import files
from typing import Annotated, Literal, Self

import yaml
from pydantic import Field, model_validator

from nightshift_core.components import ComponentId
from nightshift_core.model import StrictModel

UNKNOWN = "unknown"  # Stands for every log message that matches no template.
_METHOD = r"(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|OTHER)"
_NAME = r"[A-Za-z_][A-Za-z0-9_.]{0,63}"


class Trust(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


class Shape(StrEnum):
    CHANGE_ID = "change_id"
    EXCEPTION = "exception"
    IDENTIFIER = "identifier"
    NAMES = "names"
    NUMBER = "number"
    OPERATION = "operation"
    ROUTE = "route"
    SETTING = "setting"


# The other shapes are lists, in the YAML file.
PATTERNS = {
    Shape.CHANGE_ID: re.compile(r"chg_[a-z0-9]{1,32}"),
    # A hex ID, a UUID or the ID of a stream message. None can hold a sentence.
    Shape.IDENTIFIER: re.compile(
        r"[0-9a-f]{8,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        r"|[0-9]{1,20}-[0-9]{1,20}"
    ),
    Shape.NAMES: re.compile(rf"{_NAME}(?:, {_NAME}){{0,9}}"),
    Shape.NUMBER: re.compile(r"-?[0-9]{1,18}(?:\.[0-9]{1,9})?"),
    # A number with a unit, a boolean or a version.
    Shape.SETTING: re.compile(
        r"[0-9]{1,18}(?:\.[0-9]{1,9})?(?:ms|s|m|Ki|Mi|Gi|%)?"
        r"|[Tt]rue|[Ff]alse|v?[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}"
    ),
}


class Section(StrEnum):
    LOG_FIELDS = "log_fields"
    LOG_COLUMNS = "log_columns"
    SPAN_ATTRIBUTES = "span_attributes"
    SPAN_COLUMNS = "span_columns"
    METRIC_LABELS = "metric_labels"
    CHANGE_FIELDS = "change_fields"
    POD_FIELDS = "pod_fields"


class Rule(StrictModel):
    trust: Trust
    shape: Shape | None = None
    values: frozenset[str] | None = None
    placeholder: Annotated[str, Field(pattern=r"^[A-Z][A-Z_]{0,31}$")] | None = None

    @model_validator(mode="after")
    def _says_what_a_trusted_value_looks_like(self) -> Self:
        limits = (self.shape is not None) + (self.values is not None)
        if limits != (self.trust is Trust.TRUSTED):
            raise ValueError("a trusted field needs a shape or values, others neither")
        return self


class Operations(StrictModel):
    postgres: frozenset[str]
    redis: frozenset[str]
    other: frozenset[str]


class TelemetrySchema(StrictModel):
    schema_version: Literal[1]
    log_fields: dict[str, Rule]
    log_columns: dict[str, Rule]
    span_attributes: dict[str, Rule]
    span_columns: dict[str, Rule]
    metric_labels: dict[str, Rule]
    change_fields: dict[str, Rule]
    flags: dict[str, ComponentId]
    pod_fields: dict[str, Rule]
    metrics: frozenset[str]
    routes: frozenset[str]
    operations: Operations
    settings: frozenset[str]
    exceptions: frozenset[str]

    @classmethod
    def parse(cls, text: str) -> TelemetrySchema:
        return cls.model_validate_json(json.dumps(yaml.safe_load(text)))

    @cached_property
    def sections(self) -> dict[Section, dict[str, Rule]]:
        return {section: getattr(self, section.value) for section in Section}

    def fits(self, shape: Shape, value: str) -> bool:
        """Whether a trusted value looks as declared. `value` is ASCII."""
        if shape is Shape.EXCEPTION:
            return value in self.exceptions
        if shape is Shape.ROUTE:
            return value in self.routes
        if shape is Shape.OPERATION:
            return self._is_operation(value)
        return PATTERNS[shape].fullmatch(value) is not None

    def service_of(self, target: str) -> ComponentId | None:
        """Return the component that a change touched, also if its target is a flag."""
        if target in self.flags:
            return self.flags[target]
        return ComponentId(target) if target in set(ComponentId) else None

    def store_of(self, operation: str) -> ComponentId | None:
        """Return the store that a span's command went to, if the name shows it."""
        commands = set(operation.split(" "))
        if commands <= self.operations.postgres:
            return ComponentId.POSTGRES
        if commands <= self.operations.redis:
            return ComponentId.REDIS
        return None

    def _is_operation(self, value: str) -> bool:
        method, space, route = value.partition(" ")
        if re.fullmatch(_METHOD, method) and (not space or route in self.routes):
            return True
        return value in self.operations.other or (
            len(value) <= 100 and self.store_of(value) is not None
        )


class LogTemplate(StrictModel):
    event: str
    message: str
    severity: str
    modules: tuple[str, ...]
    fields: frozenset[str]


class LogTemplates(StrictModel):
    """Generated from the shop's source by scripts/export_log_templates.py."""

    schema_version: Literal[1]
    fields: dict[str, Trust]
    templates: tuple[LogTemplate, ...]


def _read(name: str) -> str:
    return files("nightshift_telemetry").joinpath(name).read_text(encoding="utf-8")


SCHEMA = TelemetrySchema.parse(_read("telemetry_schema.yaml"))
TEMPLATES = {
    template.event: template
    for template in LogTemplates.model_validate_json(
        _read("log_templates.json")
    ).templates
}
