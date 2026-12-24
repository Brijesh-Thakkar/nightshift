"""The model's own tools: their schemas, and how an answer is read (SEC-11)."""

import json
from typing import Any

import pytest

from nightshift_agent.submission import (
    SUBMIT,
    InvalidSubmission,
    Submission,
    read_diagnosis,
)
from nightshift_agent.tools import simple_schema, telemetry_tools
from nightshift_core.actions import ActionName
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory, Verdict
from nightshift_telemetry.toolbox import TOOLS

ALLOWED = {
    "type", "properties", "required", "items", "enum", "const", "anyOf", "$ref",
    "$defs", "description", "additionalProperties",
}  # fmt: skip


def submission(**changes: object) -> dict[str, Any]:
    return {
        "verdict": "fault",
        "root_causes": [
            {
                "component_id": "inventory",
                "component_kind": "service",
                "fault_type": "config",
                "mechanism": "The pool is too small.",
                "onset": "2026-12-21T10:05:00Z",
                "confidence": 0.8,
                "evidence_ids": ["ev_001"],
            }
        ],
        "propagation": [
            {
                "from": "inventory",
                "to": "checkout",
                "relation": "calls",
                "evidence_ids": ["ev_001"],
            }
        ],
        "rejected_hypotheses": [],
        "proposed_actions": [
            {
                "action": "rollback_deployment",
                "args": [
                    {"name": "service", "value": "inventory"},
                    {"name": "revision", "value": "6"},
                    {"name": "force", "value": "true"},
                ],
            }
        ],
        "unknowns": [],
        **changes,
    }


def test_a_submission_becomes_a_diagnosis() -> None:
    diagnosis = read_diagnosis(submission())
    assert isinstance(diagnosis, Diagnosis)
    assert diagnosis.verdict is Verdict.FAULT
    assert diagnosis.root_causes[0].rank == 1
    assert diagnosis.proposed_actions[0].args == {
        "service": "inventory",
        "revision": 6,
        "force": True,
    }


def test_the_order_of_the_causes_is_their_rank() -> None:
    first = submission()["root_causes"][0]
    second = {**first, "component_id": "redis", "component_kind": "cache"}
    diagnosis = read_diagnosis(submission(root_causes=[first, second]))
    assert [cause.rank for cause in diagnosis.root_causes] == [1, 2]


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        (None, "JSON object"),
        ({}, "verdict"),
        (submission(verdict="maybe"), "verdict"),
        (submission(root_causes=[]), "at least one root cause"),
        (submission(verdict="no_fault"), "only a fault verdict"),
        (submission(surprise=1), "surprise"),
        (submission(unknowns=["x" * 401]), "unknowns.0"),
        (submission(unknowns=["x"] * 11), "unknowns"),
        (
            submission(
                proposed_actions=[
                    {"action": "escalate", "args": [{"name": "a", "value": "1"}] * 2}
                ]
            ),
            "twice",
        ),
    ],
)
def test_a_wrong_submission_is_explained(
    arguments: dict[str, Any] | None, problem: str
) -> None:
    with pytest.raises(InvalidSubmission, match=problem) as error:
        read_diagnosis(arguments)
    assert len(str(error.value)) < 1000


def keywords(schema: object) -> set[str]:
    """Every keyword in a schema, but not the names of its properties."""
    if isinstance(schema, list):
        return set().union(*(keywords(item) for item in schema))
    if not isinstance(schema, dict):
        return set()
    found = set(schema)
    for name, value in schema.items():
        inner = value.values() if name in ("properties", "$defs") else [value]
        if name not in ("required", "enum"):
            found |= set().union(*(keywords(item) for item in inner))
    return found


ALL = [*telemetry_tools(), SUBMIT]


@pytest.mark.parametrize("tool", ALL, ids=lambda tool: tool.name)
def test_schemas_use_only_what_strict_tools_accept(tool: Any) -> None:  # noqa: ANN401
    """platform.claude.com, structured outputs, schema rules. Read December 2026."""
    schema = tool.parameters
    assert keywords(schema) <= ALLOWED
    objects = [schema, *schema.get("$defs", {}).values()]
    for item in objects:
        if item.get("type") == "object":
            assert item["additionalProperties"] is False
            assert item["required"] == list(item["properties"])


def test_the_limits_of_strict_tools() -> None:
    text = json.dumps([tool.parameters for tool in ALL])
    assert len(ALL) + 3 <= 20
    assert text.count('"anyOf"') <= 16


def test_the_schemas_name_every_choice() -> None:
    text = json.dumps(SUBMIT.parameters)
    for names in (ComponentId, FaultCategory, ActionName):
        assert all(f'"{name.value}"' in text for name in names)
    # What a strict tool can't enforce is said in words.
    assert "At most 400 characters" in text
    assert "At most 5 items" in text
    assert "between 0 and 1" in text


def test_every_telemetry_tool_is_offered_with_its_own_description() -> None:
    assert [tool.name for tool in telemetry_tools()] == list(TOOLS)
    for tool in telemetry_tools():
        assert tool.description == TOOLS[tool.name].description


def test_a_schema_that_a_strict_tool_cannot_express_is_refused() -> None:
    with pytest.raises(ValueError, match="oneOf"):
        simple_schema({"oneOf": []})
    with pytest.raises(ValueError, match="any key"):
        simple_schema({"type": "object", "additionalProperties": {"type": "string"}})


def test_the_submission_has_every_field_of_a_diagnosis() -> None:
    assert set(Submission.model_fields) == set(Diagnosis.model_fields) - {
        "schema_version"
    }
