"""Write log_templates.json from the shop's source (PRD section 6.5).

The sanitizer runs where lab/ doesn't exist, so it gets its own copy.

The list is read from the syntax tree, so no service has to run. A log call that isn't
fully constant stops the export, because its text could carry a client's input.
"""

import ast
import json
import re
from pathlib import Path
from typing import TypedDict

from local_postgres import ROOT

from nightshift_shop.logs import FIELDS

SHOP = ROOT / "lab" / "services"
SOURCE = SHOP / "src" / "nightshift_shop"
OUTPUT = SHOP / "log_templates.json"
AGENT_COPY = ROOT / "packages/telemetry/src/nightshift_telemetry/log_templates.json"
LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "critical", "exception", "log"}
)
EVENT = re.compile(r"[a-z][a-z0-9_]*")


class Template(TypedDict):
    event: str
    message: str
    severity: str
    modules: list[str]
    fields: list[str]


class Catalogue(TypedDict):
    schema_version: int
    fields: dict[str, str]
    templates: list[Template]


class LogCallError(ValueError):
    """A log call in the source that can't be described by a fixed template."""


def collect(source: Path) -> Catalogue:
    templates: dict[str, Template] = {}
    for path in sorted(source.rglob("*.py")):
        module = ".".join(path.relative_to(source).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LOG_METHODS
                # A call without arguments, such as task.exception(), writes no log.
                and (node.args or node.keywords)
            ):
                add(templates, node, node.func.attr, f"{path}:{node.lineno}", module)
    return {
        "schema_version": 1,
        "fields": {name: str(FIELDS[name]) for name in sorted(FIELDS)},
        "templates": [templates[event] for event in sorted(templates)],
    }


def add(
    templates: dict[str, Template], call: ast.Call, method: str, where: str, module: str
) -> None:
    event, message = constants(call, where)
    if not EVENT.fullmatch(event):
        raise LogCallError(f"{where}: {event!r} is not a valid event name")
    names = []
    for keyword in call.keywords:
        if keyword.arg is None or keyword.arg not in FIELDS:
            raise LogCallError(f"{where}: field {keyword.arg} is not in logs.FIELDS")
        names.append(keyword.arg)
    known = templates.setdefault(
        event,
        {
            "event": event,
            "message": message,
            "severity": method,
            "modules": [],
            "fields": [],
        },
    )
    if (known["message"], known["severity"]) != (message, method):
        raise LogCallError(f"{where}: event {event!r} already has another meaning")
    known["modules"] = sorted({*known["modules"], module})
    known["fields"] = sorted({*known["fields"], *names})


def constants(call: ast.Call, where: str) -> tuple[str, str]:
    values = [
        argument.value
        for argument in call.args
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str)
    ]
    if len(call.args) != 2 or len(values) != 2:
        raise LogCallError(f"{where}: the event and message must be two plain strings")
    return values[0], values[1]


def render(catalogue: Catalogue) -> str:
    return json.dumps(catalogue, indent=2) + "\n"


def main() -> None:
    text = render(collect(SOURCE))
    for path in (OUTPUT, AGENT_COPY):
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
