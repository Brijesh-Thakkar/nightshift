"""Scripted models and a made-up incident for the tests of the agent's loop."""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from bundle_builder import BundleBuilder
from memory_backend import MemoryBackend
from tool_incident import WHOLE, WINDOW, incident

from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.fake import FAKE_MODEL, FAKE_PRICE, FakeAdapter, answer
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import (
    ModelTurn,
    Reply,
    Request,
    Results,
    ToolCall,
)
from nightshift_telemetry.toolbox import Toolbox

LATENCY = {"metric": "latency_p95_ms", "agg": "avg", "window": WINDOW}

type Turn = Reply | CallFailed | Callable[[Request], Reply | CallFailed]
type Calls = tuple[str, Mapping[str, Any]]


def ask(*calls: Calls, input: int = 1000) -> Reply:
    """A turn that asks for tools, all in parallel."""
    made = tuple(
        ToolCall(call_id=f"call_{name}_{index}", name=name, arguments=dict(arguments))
        for index, (name, arguments) in enumerate(calls)
    )
    return answer(calls=made, input=input)


def hypothesis(
    number: int, component: str, confidence: float, **changes: object
) -> dict[str, Any]:
    return {
        "id": f"h{number}",
        "component_id": component,
        "fault_type": "config",
        "claim": "It broke first.",
        "status": "open",
        "confidence": confidence,
        "evidence_for": [],
        "evidence_against": [],
        **changes,
    }


LEDGER: Calls = (
    "update_ledger",
    {
        "hypotheses": [
            hypothesis(1, "inventory", 0.7),
            hypothesis(2, "postgres", 0.2),
            hypothesis(3, "payment", 0.1),
        ]
    },
)
CHANGES: Calls = ("list_changes", {"window": WHOLE, "service": None})
MEASURE: Calls = ("query_metric", {"service": "inventory", **LATENCY})
NORMAL: Calls = ("query_metric", {"service": "catalog", **LATENCY})


def edge(source: str, target: str, evidence: str = "ev_004") -> dict[str, Any]:
    return {
        "from": source,
        "to": target,
        "relation": "calls",
        "evidence_ids": [evidence],
    }


def submit(**changes: object) -> Calls:
    """The right answer to the made-up incident. ev_004 is the call MEASURE."""
    fields: dict[str, Any] = {
        "verdict": "fault",
        "root_causes": [
            {
                "component_id": "inventory",
                "component_kind": "service",
                "fault_type": "config",
                "mechanism": "Its connection pool was made too small.",
                "onset": "2026-12-21T10:05:00Z",
                "confidence": 0.8,
                "evidence_ids": ["ev_003", "ev_004"],
            }
        ],
        "propagation": [edge("inventory", "checkout"), edge("checkout", "gateway")],
        "rejected_hypotheses": [],
        "proposed_actions": [],
        "unknowns": [],
    }
    return "submit_diagnosis", fields | changes


def verdict(name: str, **changes: object) -> Calls:
    return submit(verdict=name, root_causes=[], propagation=[], **changes)


def review(judgement: str = "supported", confidence: float | None = None) -> Reply:
    lower = [] if confidence is None else [{"rank": 1, "confidence": confidence}]
    arguments = {"judgement": judgement, "confidences": lower, "reasons": ["ev_004"]}
    return ask(("submit_review", arguments))


# ev_001 and ev_002 come from triage, so these two get ev_003 and ev_004.
WORK = [ask(LEDGER), ask(CHANGES, MEASURE)]


def is_review(request: Request) -> bool:
    return any(tool.name == "submit_review" for tool in request.tools)


class Script:
    """Gives the turns in order. The second reader has turns of its own.

    A turn is chosen by how many turns the conversation has already, so a restarted
    process goes on where the conversation stands. A turn that was dropped isn't in the
    conversation, so those need `in_order`.
    """

    def __init__(
        self,
        turns: Sequence[Turn],
        reader: Sequence[Turn] = (),
        *,
        in_order: bool = False,
    ) -> None:
        self.turns, self.reader = turns, reader or [review()]
        self.in_order = in_order
        self.counts = {False: 0, True: 0}

    def __call__(self, request: Request) -> Reply | CallFailed:
        reading = is_review(request)
        turns = self.reader if reading else self.turns
        if self.in_order or reading:
            position = self.counts[reading]
        else:
            position = sum(isinstance(m, ModelTurn) for m in request.messages)
        self.counts[reading] += 1
        turn = turns[min(position, len(turns) - 1)]
        return turn(request) if callable(turn) else turn


def fake_gateway(script: Callable[[Request], Reply | CallFailed]) -> Gateway:
    return Gateway(FakeAdapter(script), FAKE_MODEL, price=FAKE_PRICE, clock=lambda: 0.0)


def requests_of(gateway: Gateway) -> list[Request]:
    adapter = gateway._adapter
    assert isinstance(adapter, FakeAdapter)
    return adapter.requests


def tool_results(request: Request) -> list[Any]:
    """What the model was told in tool results, as JSON where it is JSON."""
    found: list[Any] = []
    for message in request.messages:
        if isinstance(message, Results):
            for result in message.results:
                try:
                    found.append(json.loads(result.content))
                except ValueError:
                    found.append(result.content)
    return found


def new_toolbox(builder: BundleBuilder | None = None) -> Toolbox:
    return Toolbox(MemoryBackend(builder or incident()))
