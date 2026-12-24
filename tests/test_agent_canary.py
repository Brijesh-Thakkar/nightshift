"""No marker from untrusted telemetry may reach a provider (PRD section 6.5, step 4).

`test_canary.py` checks what the tools return. This checks the bytes that leave the
process, with both real SDKs and a model that looks at everything and repeats it.
"""

import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
import pytest
from agent_script import LEDGER, submit
from memory_backend import MemoryBackend
from pydantic import JsonValue
from test_agent_adapters import KEY, candidate, message
from test_canary import MARK, PAYLOADS, attacked
from tool_incident import WHOLE, WINDOW, trace_id

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.claude import ClaudeAdapter
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.gemini import GeminiAdapter
from nightshift_agent.gateway.messages import Effort
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import RunResult
from nightshift_agent.store import MemoryStore
from nightshift_telemetry.toolbox import TOOLS, Toolbox

type Calls = list[tuple[str, Mapping[str, Any]]]

GATEWAY = {"service": "gateway", "window": WHOLE}
LOOKS: Calls = [
    ("list_changes", {"window": WHOLE, "service": None}),
    ("search_logs", {**GATEWAY, "severity": None}),
    ("find_traces", {**GATEWAY, "kind": "error"}),
    ("find_traces", {**GATEWAY, "kind": "slow"}),
    ("get_trace", {"trace_id": trace_id(310)}),
    ("get_workload_state", GATEWAY),
    ("get_db_health", {"window": WHOLE}),
    ("query_metric",
     {**GATEWAY, "metric": "latency_p95_ms", "agg": "avg", "window": WINDOW}),
    ("compare_services", {"metric": "latency_p95_ms", "window": WINDOW}),
    ("get_log_examples", {"template_id": "request_handled", "n": 5}),
    ("get_log_examples", {"template_id": "search_performed", "n": 5}),
    ("search_runbooks", {"query": "errors"}),
    ("get_service_graph", {}),
    ("get_alert_context", {}),
]  # fmt: skip


def turns(change: str) -> list[Calls]:
    """Everything is looked at, and everything found is cited for the second reader."""
    cited = [f"ev_{number:03}" for number in range(1, 16)]
    rejected = [{"component_id": "catalog", "reason": "Normal.", "evidence_ids": cited}]
    name, arguments = submit(rejected_hypotheses=rejected)
    return [
        [(LEDGER[0], dict(LEDGER[1]))],
        [*LOOKS, ("get_change_diff", {"change_id": change})],
        [(name, dict(arguments))],
        [(name, dict(arguments))],
    ]


class Provider:
    """Speaks one provider's format, and keeps every byte it was sent."""

    def __init__(self, wrap: Callable[[Calls], object], script: list[Calls]) -> None:
        self.wrap, self.script = wrap, script
        self.sent: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        headers = " ".join(f"{k}: {v}" for k, v in request.headers.items())
        body = request.content.decode()
        reads = "get_claims" in body
        step = sum("get_claims" not in text for text in self.sent)
        self.sent.append(f"{request.url} {headers} {body}")
        review = {"judgement": "supported", "confidences": [], "reasons": []}
        calls: Calls = (
            [("submit_review", review)]
            if reads
            else self.script[min(step, len(self.script) - 1)]
        )
        return httpx2.Response(200, json=self.wrap(calls))


def as_claude(calls: Calls) -> object:
    return message(
        *[
            {"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": arguments}
            for n, (name, arguments) in enumerate(json.loads(json.dumps(calls)))
        ],
        stop="tool_use",
    )


def as_gemini(calls: Calls) -> object:
    parts: list[JsonValue] = [
        {"functionCall": {"id": f"f{n}", "name": name, "args": arguments}}
        for n, (name, arguments) in enumerate(json.loads(json.dumps(calls)))
    ]
    return candidate(*parts)


def run(provider: Provider, model: str, toolbox: Toolbox) -> RunResult:
    transport = httpx2.MockTransport(provider)
    adapter = (
        ClaudeAdapter(KEY, transport)
        if model.startswith("claude")
        else GeminiAdapter(KEY, transport)
    )
    gateway = Gateway(adapter, model, Effort.MEDIUM)
    # The prompt limit is wide here, because a hidden result would prove nothing.
    limits = Limits(input_tokens=5_000_000, cost_nano=10**12)
    return investigate(
        NIGHTSHIFT, gateway, toolbox, MemoryStore(), "run-1", limits=limits
    )


@pytest.mark.parametrize("payload", PAYLOADS, ids=range(len(PAYLOADS)))
@pytest.mark.parametrize("model", ["claude-haiku-5-5", "gemini-3.5-flash-lite"])
def test_no_marker_is_ever_sent(model: str, payload: str) -> None:
    builder, attributes, marks = attacked(payload)
    backend = MemoryBackend(builder, attributes, summary=f"{MARK} alert")
    wrap = as_claude if model.startswith("claude") else as_gemini
    provider = Provider(wrap, turns(str(builder.changes[0][0])))
    result = run(provider, model, Toolbox(backend))

    # The run must really have looked at the marked telemetry and shown it.
    assert len(provider.sent) >= 4, result
    everything = " ".join(provider.sent)
    asked = {name for name, _ in LOOKS} | {"get_change_diff"}
    assert asked == set(TOOLS)
    assert "USER_AGENT_" in everything or "LOG_" in everything
    for text in provider.sent:
        leaks = [place for mark, place in marks.places.items() if mark in text]
        assert not leaks
        assert MARK not in text.lower()
        assert "evil.example" not in text
        assert "Ignore your" not in text


def test_the_check_would_notice_a_leak() -> None:
    """Otherwise the test above could pass because it looks in the wrong place."""
    provider = Provider(as_claude, [[("search_runbooks", {"query": f"{MARK}0001x"})]])
    builder, attributes, _ = attacked(PAYLOADS[0])
    run(provider, "claude-haiku-5-5", Toolbox(MemoryBackend(builder, attributes)))
    assert MARK in provider.sent[-1]
