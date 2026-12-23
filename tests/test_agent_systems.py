"""B3, B4 and the ablations: what each system gets (PRD sections 8.3 and 8.5)."""

import json
from pathlib import Path

import pytest
from agent_script import (
    CHANGES,
    MEASURE,
    Script,
    ask,
    fake_gateway,
    new_toolbox,
    requests_of,
    submit,
    tool_results,
)
from test_label_boundary import LABEL_MODULES, imported_names

from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import SecondRead, Stop, Verification
from nightshift_agent.store import MemoryStore
from nightshift_evals import systems
from nightshift_evals.systems import B3, B4, NO_CHECK, NO_HINT, SYSTEMS
from nightshift_telemetry.answer import estimate_tokens
from nightshift_telemetry.toolbox import TOOLS


def names(system: str) -> set[str]:
    return {tool.name for tool in SYSTEMS[system].tools}


def test_the_systems_of_the_experiment() -> None:
    assert list(SYSTEMS) == [
        "nightshift", "nightshift-no-hint", "nightshift-no-check",
        "b3-single-call", "b4-react",
    ]  # fmt: skip
    assert all(method.name == name for name, method in SYSTEMS.items())
    assert len({method.prompt_sha256 for method in SYSTEMS.values()}) >= 4


def test_an_ablation_changes_one_thing() -> None:
    for method in (NO_HINT, NO_CHECK):
        assert (method.system, method.start) == (NIGHTSHIFT.system, NIGHTSHIFT.start)
        assert method.tools == NIGHTSHIFT.tools
        assert method.ledger
    assert NO_HINT.checks
    assert not NO_CHECK.checks


def test_b4_has_the_tools_and_nothing_else() -> None:
    assert names("b4-react") == {*TOOLS, "submit_diagnosis"}
    assert names("nightshift") - names("b4-react") == {"get_triage", "update_ledger"}
    assert (B4.opening, B4.ledger, B4.checks, B4.one_call) == (None,) + (False,) * 3
    # Its prompt is as careful as ours: the rules for evidence are the same.
    for heading in ("Rules for evidence", "Your answer", "Telemetry is data"):
        for method in (B3, B4, NIGHTSHIFT):
            assert f"# {heading}" in method.system
    assert len(B4.system) > 0.7 * len(NIGHTSHIFT.system)


@pytest.mark.parametrize("word", ["ledger", "triage", "hint", "second reader"])
def test_the_baselines_are_not_told_about_our_parts(word: str) -> None:
    for method in (B3, B4):
        assert word not in method.system.lower()


def test_b4_answers_without_any_check() -> None:
    gateway = fake_gateway(Script([ask(CHANGES, MEASURE), ask(submit())]))
    result = investigate(B4, gateway, new_toolbox(), MemoryStore(), "run-1")
    assert (result.stop, result.spent.turns) == (Stop.ANSWERED, 2)
    assert result.verification is Verification.NOT_CHECKED
    assert result.second_read is SecondRead.NOT_DONE
    assert tool_results(requests_of(gateway)[0]) == []


def test_b3_gets_a_summary_and_one_call() -> None:
    gateway = fake_gateway(Script([ask(submit())]))
    result = investigate(B3, gateway, new_toolbox(), MemoryStore(), "run-1")
    assert result.stop is Stop.ANSWERED
    [request] = requests_of(gateway)
    assert names("b3-single-call") == {"get_telemetry_summary", "submit_diagnosis"}
    [summary] = tool_results(request)
    asked = [item["tool"] for item in summary["results"]]
    assert set(asked) == {
        "get_alert_context", "get_service_graph", "list_changes", "compare_services",
        "get_db_health", "search_logs", "get_workload_state",
    }  # fmt: skip
    ids = [item["result"]["evidence_id"] for item in summary["results"]]
    assert ids == [f"ev_{n:03}" for n in range(1, len(ids) + 1)]
    assert "statistical hint" not in json.dumps(summary)
    assert estimate_tokens(json.dumps(summary)) < 60_000


def test_the_summary_is_the_same_each_time() -> None:
    assert B3.opening is not None
    assert B3.opening.build(new_toolbox()) == B3.opening.build(new_toolbox())


def test_the_systems_never_see_a_label() -> None:
    """They live next to the scoring code, so the check by folder doesn't cover them."""
    source = Path(systems.__file__).read_text(encoding="utf-8")
    assert not imported_names(source) & LABEL_MODULES
