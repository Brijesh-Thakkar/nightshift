"""telemetry_schema.yaml agrees with the shop, and refuses mistakes (PRD 6.5)."""

import ast
import json
import re
from pathlib import Path

import pytest
import yaml
from export_log_templates import AGENT_COPY, OUTPUT
from pydantic import ValidationError

from nightshift_core.components import ComponentId
from nightshift_telemetry.schema import SCHEMA, Section, TelemetrySchema, Trust

ROOT = Path(__file__).resolve().parent.parent
SHOP = ROOT / "lab/services/src/nightshift_shop"
SOURCE = ROOT / "packages/telemetry/src/nightshift_telemetry/telemetry_schema.yaml"


def test_the_agent_has_the_shops_own_templates() -> None:
    message = "The copy is stale. Run 'make log-templates'."
    assert AGENT_COPY.read_bytes() == OUTPUT.read_bytes(), message


def test_log_fields_have_the_trust_that_the_shop_declares() -> None:
    declared = json.loads(OUTPUT.read_text(encoding="utf-8"))["fields"]
    rules = SCHEMA.sections[Section.LOG_FIELDS]
    assert {name: rule.trust.value for name, rule in rules.items()} == declared


def test_routes_are_the_shops_routes() -> None:
    found = set()
    for path in (SHOP / "services").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"get", "put", "post", "delete", "patch"}
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "router"
                and isinstance(node.args[0], ast.Constant)
            ):
                found.add(str(node.args[0].value))
    assert len(found) > 10
    assert found | {"unmatched"} == SCHEMA.routes


def test_each_flag_belongs_to_the_service_that_reads_it() -> None:
    source = ast.parse((SHOP / "flags.py").read_text(encoding="utf-8"))
    declared = {
        str(field.target.id)
        for node in source.body
        if isinstance(node, ast.ClassDef) and node.name == "Flags"
        for field in node.body
        if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
    }
    readers: dict[str, set[str]] = {}
    for path in (SHOP / "services").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for flag in re.findall(r"flags\.current\.([a-z_]+)", text):
            readers.setdefault(flag, set()).add(path.stem.replace("_", "-"))
    assert declared
    assert set(readers) == declared
    assert {flag: {owner.value} for flag, owner in SCHEMA.flags.items()} == readers


def test_every_flag_can_be_the_target_of_a_change() -> None:
    flags, targets = SCHEMA.flags, SCHEMA.change_fields["target"].values
    components = [component.value for component in ComponentId]
    assert sorted(targets or ()) == sorted([*components, *flags])
    assert sorted(SCHEMA.log_fields["flag"].values or ()) == sorted(flags)


@pytest.mark.parametrize(
    ("target", "service"),
    [
        ("payment_fallback", ComponentId.PAYMENT),
        ("cart", ComponentId.CART),
        ("CHANGE_TARGET_1234567890", None),
    ],
)
def test_a_change_belongs_to_a_service(
    target: str, service: ComponentId | None
) -> None:
    assert SCHEMA.service_of(target) is service


def test_every_metric_of_the_shop_is_known() -> None:
    text = "".join(p.read_text(encoding="utf-8") for p in SHOP.rglob("*.py"))
    names = re.findall(
        r"(?:create_counter|create_histogram|gauge)\(\s*\"([a-z._]+)\"", text
    )
    assert len(names) > 10
    assert set(names) <= SCHEMA.metrics


@pytest.mark.parametrize(
    "name",
    [
        "http.target", "http.url", "http.user_agent", "url.path", "url.query",
        "url.full", "user_agent.original", "db.statement", "db.query.text",
    ],
)  # fmt: skip
def test_text_from_a_client_is_untrusted_in_spans(name: str) -> None:
    rule = SCHEMA.sections[Section.SPAN_ATTRIBUTES][name]
    assert rule.trust is Trust.UNTRUSTED


def test_free_text_is_untrusted() -> None:
    change = SCHEMA.sections[Section.CHANGE_FIELDS]
    assert change["summary"].trust is Trust.UNTRUSTED


@pytest.mark.parametrize(
    ("operation", "component"),
    [
        ("SELECT", ComponentId.POSTGRES),
        ("HSET EXPIRE", ComponentId.REDIS),
        ("HSET SELECT", None),
        ("GET", None),
        ("DELETE", None),
        ("GET /products", None),
        ("", None),
    ],
)
def test_a_command_shows_which_store_was_used(
    operation: str, component: ComponentId | None
) -> None:
    assert SCHEMA.store_of(operation) is component


def changed(path: list[str], value: object) -> str:
    data = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return yaml.safe_dump(data)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (["schema_version"], 2),
        (["surprise"], {}),
        (["flags", "x"], "somewhere"),
        (["log_fields", "x"], {}),
        (["log_fields", "x"], {"trust": "maybe"}),
        (["log_fields", "x"], {"trust": "trusted"}),
        (["log_fields", "x"], {"trust": "trusted", "shape": "anything"}),
        (["log_fields", "x"], {"trust": "trusted", "shape": "number", "values": ["a"]}),
        (["log_fields", "x"], {"trust": "untrusted", "shape": "number"}),
        (["log_fields", "x"], {"trust": "untrusted", "placeholder": "lower"}),
    ],
)
def test_a_mistake_in_the_schema_is_refused(path: list[str], value: object) -> None:
    with pytest.raises(ValidationError):
        TelemetrySchema.parse(changed(path, value))


def test_the_schema_itself_is_accepted() -> None:
    assert TelemetrySchema.parse(SOURCE.read_text(encoding="utf-8")) == SCHEMA
