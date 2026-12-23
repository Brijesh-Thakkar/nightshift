"""The systems that use an LLM: B3, B4, the agent and its ablations (PRD 8.3 and 8.5).

They all run through the agent's loop, so they share the model, the tools, the limits,
the retries and the answer format. Only what is listed here differs.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime
from importlib.resources import files

from nightshift_agent.method import NIGHTSHIFT, Method, Opening, triage_opening
from nightshift_agent.prompts import load_prompt
from nightshift_core.components import ComponentId
from nightshift_telemetry.answer import compact, estimate_tokens
from nightshift_telemetry.toolbox import Toolbox

MAX_SUMMARY_TOKENS = 50_000
MAX_SUMMARY_CALLS = 40  # The same limit as for the other systems.
# These run no code of the shop, so they have no logs and no pods of their own.
STORES = {ComponentId.POSTGRES, ComponentId.REDIS, ComponentId.PAYMENT_PROVIDER}


def _prompt(name: str) -> str:
    folder = files("nightshift_evals.baselines").joinpath("prompts")
    return folder.joinpath(f"{name}.md").read_text("utf-8").strip()


def summarize(toolbox: Toolbox) -> str:
    """Give one call the results that anybody would look at first.

    It uses the same tools as the others, so nothing is hidden from B3 and nothing is
    added. The questions are fixed and don't depend on what the answers show.
    """
    observed = toolbox.observe()
    window = {"start": _time(observed.start), "end": _time(observed.end)}
    since_onset = {"start": _time(observed.onset), "end": _time(observed.end)}
    results: list[dict[str, object]] = []
    left_out: list[str] = []
    room = MAX_SUMMARY_TOKENS

    def ask(tool: str, **arguments: object) -> object:
        nonlocal room
        if room <= 0 or len(results) >= MAX_SUMMARY_CALLS:
            left_out.append(tool)
            return {}
        content = toolbox.call(tool, arguments).content
        room -= estimate_tokens(content)
        result = json.loads(content)
        results.append({"tool": tool, "arguments": arguments, "result": result})
        return result

    alert = ask("get_alert_context")
    ask("get_service_graph")
    ask("list_changes", window=window, service=None)
    rows = alert.get("rows", []) if isinstance(alert, dict) else []
    for metric in dict.fromkeys(row["metric"] for row in rows):
        ask("compare_services", metric=metric, window=since_onset)
    ask("get_db_health", window=since_onset)
    called = {end for edge in observed.edges for end in (edge.caller, edge.callee)}
    services = sorted((called | {observed.alert_service}) - STORES)
    for tool, extra in (
        ("search_logs", {"severity": "error"}),
        ("get_workload_state", {}),
    ):
        for service in services:
            ask(tool, service=service.value, window=since_onset, **extra)
    return compact({"results": results, "left_out_for_length": left_out})


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


NO_HINT = replace(
    NIGHTSHIFT, name="nightshift-no-hint", opening=triage_opening(hint=False)
)
NO_CHECK = replace(NIGHTSHIFT, name="nightshift-no-check", checks=False)
B3 = Method(
    name="b3-single-call",
    system=_prompt("b3_single_call"),
    start=_prompt("b3_start"),
    opening=Opening(
        "get_telemetry_summary",
        "The alert, the service graph, the changes and the state of every service."
        " Already called for you.",
        summarize,
    ),
    telemetry=False,
    one_call=True,
)
B4 = Method(name="b4-react", system=_prompt("b4_react"), start=load_prompt("start"))

SYSTEMS: dict[str, Method] = {
    method.name: method for method in (NIGHTSHIFT, NO_HINT, NO_CHECK, B3, B4)
}
