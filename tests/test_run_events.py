"""Public events have a fixed shape, whoever wrote them (SEC-11)."""

import json

import pytest
from pydantic import ValidationError

from nightshift_runs.events import EVENT, ToolUsed


def test_an_event_survives_the_database() -> None:
    event = ToolUsed(
        tool="list_changes",
        evidence_id="ev_001",
        arguments="{}",
        is_error=False,
        result="{}",
    )
    assert EVENT.validate_json(event.model_dump_json()) == event


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "label", "fault_id": "F01"},
        {"kind": "run_resumed", "note": "anything"},
        {"kind": "answer_checked", "passed": "yes", "reasons": []},
        {"kind": "tool_used", "tool": "Rm -rf", "evidence_id": None,
         "arguments": None, "is_error": True, "result": ""},
        {"kind": "tool_used", "tool": "a", "evidence_id": None,
         "arguments": None, "is_error": True, "result": "x" * 16_001},
    ],
)  # fmt: skip
def test_other_shapes_are_refused(event: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EVENT.validate_json(json.dumps(event))
