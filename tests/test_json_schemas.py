"""The committed JSON Schemas must match the code."""

import json

import pytest
from export_schemas import SCHEMA_DIR, render


def test_exactly_the_four_schemas_are_committed() -> None:
    assert sorted(render()) == ["alert", "diagnosis", "label", "manifest"]
    committed = {path.name for path in SCHEMA_DIR.iterdir()}
    assert committed == {f"{name}.schema.json" for name in render()}


@pytest.mark.parametrize("name", ["alert", "diagnosis", "label", "manifest"])
def test_json_schema_is_current(name: str) -> None:
    committed = (SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8")
    assert committed == render()[name], f"{name} is stale. Run 'make schemas'."


def test_schemas_use_the_field_names_of_the_file_format() -> None:
    edge = json.loads(render()["diagnosis"])["$defs"]["PropagationEdge"]
    assert set(edge["required"]) == {"from", "to", "relation", "evidence_ids"}
    assert edge["additionalProperties"] is False
