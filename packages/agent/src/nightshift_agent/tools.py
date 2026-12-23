"""Describe tools to a model, with schemas that both providers accept.

Claude's strict tools refuse most limits, such as `maxItems`. Those become words in the
description, and our own strict models check them when the call arrives.
"""

import json
from collections.abc import Mapping
from typing import Any

from pydantic import JsonValue, ValidationError

from nightshift_agent.gateway.messages import ToolSpec
from nightshift_core.model import StrictModel
from nightshift_telemetry.toolbox import TOOLS

MAX_PROBLEMS = 5
_KEPT = ("type", "enum", "const", "required")
_DROPPED = {"title", "default", "description", "uniqueItems"}
_WORDS = {
    "minItems": "At least {} items.",
    "maxItems": "At most {} items.",
    "minLength": "At least {} characters.",
    "maxLength": "At most {} characters.",
    "pattern": "Must match {}.",
}


def describe(name: str, description: str, arguments: type[StrictModel]) -> ToolSpec:
    schema = simple_schema(arguments.model_json_schema())
    schema.pop("description", None)
    return ToolSpec(name=name, description=description, parameters=schema)


def telemetry_tools() -> tuple[ToolSpec, ...]:
    return tuple(
        describe(name, tool.description, tool.arguments) for name, tool in TOOLS.items()
    )


def simple_schema(schema: Mapping[str, Any]) -> dict[str, JsonValue]:
    """Keep what a strict tool can enforce, and say the rest in words."""
    if "$ref" in schema:
        return {"$ref": schema["$ref"]}
    words = [str(schema["description"])] if "description" in schema else []
    kept: dict[str, JsonValue] = {}
    for name, value in schema.items():
        if name in _KEPT:
            kept[name] = value
        elif name == "items":
            kept[name] = simple_schema(value)
        elif name == "anyOf":
            kept[name] = [simple_schema(option) for option in value]
        elif name in ("properties", "$defs"):
            kept[name] = {key: simple_schema(inner) for key, inner in value.items()}
        elif name == "additionalProperties":
            if value is not False:
                raise ValueError("a strict tool can't take an object with any key")
            kept[name] = False
        elif name in _WORDS:
            words.append(_WORDS[name].format(value))
        elif name == "format" and value == "date-time":
            words.append("A UTC time such as 2026-12-21T10:05:00Z.")
        elif name == "minimum":
            words.append(f"A number between {value} and {schema['maximum']}.")
        elif name not in _DROPPED and name != "maximum":
            raise ValueError(f"a strict tool can't express {name}")
    if "properties" in kept:  # Every property is sent, and null stands for "none".
        kept["required"] = list(schema["properties"])
    if words:
        kept["description"] = " ".join(words)
    return kept


def read_arguments[M: StrictModel](
    model: type[M], arguments: Mapping[str, JsonValue] | None
) -> M:
    """Check a call against its strict model. Raises InvalidArguments."""
    if arguments is None:
        raise InvalidArguments("the arguments must be a JSON object")
    try:
        return model.model_validate_json(json.dumps(arguments, allow_nan=False))
    except ValidationError as error:
        raise InvalidArguments(problems(error)) from None
    except (ValueError, RecursionError) as error:
        raise InvalidArguments("the arguments aren't valid JSON") from error


class InvalidArguments(Exception):
    """The call doesn't fit its schema. The text is short and goes to the model."""


def problems(error: ValidationError) -> str:
    """Name what is wrong and never repeat what was sent."""
    found = error.errors(include_url=False, include_input=False, include_context=False)
    lines = [
        f"{'.'.join(str(part)[:40] for part in item['loc'])}: {item['msg']}"[:180]
        for item in found[:MAX_PROBLEMS]
    ]
    return "; ".join(line.removeprefix(": ") for line in lines)
