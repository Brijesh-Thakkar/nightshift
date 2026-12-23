"""The ledger, and what must be done before an answer is taken (PRD 6.1, step 2)."""

from typing import Any

import pytest
from memory_backend import MemoryBackend
from tool_incident import BEFORE, WHOLE, WINDOW, incident

from nightshift_agent.ledger import UPDATE, Ledger, missing_steps, read_update
from nightshift_agent.submission import read_diagnosis
from nightshift_agent.tools import InvalidArguments
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis
from nightshift_telemetry.toolbox import Toolbox


def hypothesis(number: int, component: str, **changes: object) -> dict[str, Any]:
    return {
        "id": f"h{number}",
        "component_id": component,
        "fault_type": "config",
        "claim": "It broke.",
        "status": "open",
        "confidence": 0.2,
        "evidence_for": [],
        "evidence_against": [],
        **changes,
    }


THREE = [
    hypothesis(1, "inventory", confidence=0.7),
    hypothesis(2, "postgres"),
    hypothesis(3, "payment"),
]
LATENCY = {"metric": "latency_p95_ms", "agg": "avg", "window": WINDOW}


class Desk:
    """A toolbox and a ledger, as the loop holds them."""

    def __init__(self, *hypotheses: dict[str, Any]) -> None:
        self.toolbox = Toolbox(MemoryBackend(incident()))
        self.ledger = Ledger()
        if hypotheses:
            self.update(*hypotheses)

    def update(self, *hypotheses: dict[str, Any]) -> None:
        update = read_update({"hypotheses": list(hypotheses)})
        self.ledger.update(update, self.toolbox.evidence)

    def look_at_changes(self, **arguments: object) -> None:
        self.toolbox.call("list_changes", {"window": WHOLE, **arguments})

    def missing(self, diagnosis: Diagnosis) -> str:
        found = missing_steps(
            self.ledger, self.toolbox.evidence, self.toolbox.observe(), diagnosis
        )
        return " | ".join(found)


def fault(component: str = "inventory") -> Diagnosis:
    return read_diagnosis(
        {
            "verdict": "fault",
            "root_causes": [
                {
                    "component_id": component,
                    "component_kind": "service",
                    "fault_type": "config",
                    "mechanism": "x",
                    "onset": "2026-12-21T10:05:00Z",
                    "confidence": 0.8,
                    "evidence_ids": [],
                }
            ],
            "propagation": [],
            "rejected_hypotheses": [],
            "proposed_actions": [],
            "unknowns": [],
        }
    )


def other(verdict: str) -> Diagnosis:
    empty: dict[str, Any] = {"root_causes": [], "propagation": []}
    empty |= {"rejected_hypotheses": [], "proposed_actions": [], "unknowns": []}
    return read_diagnosis({"verdict": verdict, **empty})


# The ledger


def test_an_update_adds_and_changes() -> None:
    desk = Desk(*THREE)
    desk.update(hypothesis(1, "inventory", status="rejected"))
    assert [h.id for h in desk.ledger.hypotheses] == ["h1", "h2", "h3"]
    assert desk.ledger.hypotheses[0].status == "rejected"


def test_the_favourite_is_the_most_confident_open_one() -> None:
    desk = Desk(*THREE)
    assert desk.ledger.favourite is not None
    assert desk.ledger.favourite.id == "h1"
    desk.update(hypothesis(1, "inventory", confidence=0.9, status="rejected"))
    assert desk.ledger.favourite.id == "h2"
    desk.update(*(hypothesis(n, "cart", status="rejected") for n in (2, 3)))
    assert desk.ledger.favourite.id == "h1"  # None is open, so the best of the rest.
    assert Ledger().favourite is None


def test_evidence_must_exist() -> None:
    with pytest.raises(InvalidArguments, match="ev_009"):
        Desk(hypothesis(1, "inventory", evidence_for=["ev_009"]))
    desk = Desk()
    desk.look_at_changes()
    desk.update(hypothesis(1, "inventory", evidence_against=["ev_001"]))


def test_a_refused_update_changes_nothing() -> None:
    desk = Desk(*THREE)
    before = desk.ledger.hypotheses
    with pytest.raises(InvalidArguments):
        desk.update(
            hypothesis(1, "cart"), hypothesis(2, "cart", evidence_for=["ev_009"])
        )
    assert desk.ledger.hypotheses == before


@pytest.mark.parametrize(
    "arguments",
    [
        {"hypotheses": []},
        {"hypotheses": [hypothesis(1, "nobody")]},
        {"hypotheses": [hypothesis(1, "cart", id="x")]},
        {"hypotheses": [hypothesis(1, "cart"), hypothesis(1, "redis")]},
        None,
    ],
)
def test_a_wrong_update_is_refused(arguments: dict[str, Any] | None) -> None:
    with pytest.raises(InvalidArguments):
        read_update(arguments)


def test_the_tool_is_described() -> None:
    assert UPDATE.name == "update_ledger"


# Before an answer is taken


def test_everything_is_missing_at_first() -> None:
    text = Desk().missing(fault())
    assert "three hypotheses" in text
    assert "change log" in text
    assert "favourite" in text


def ready() -> Desk:
    desk = Desk(*THREE)
    desk.look_at_changes()
    desk.toolbox.call("query_metric", {"service": "inventory", **LATENCY})
    return desk


@pytest.mark.parametrize("verdict", ["fault", "no_fault", "insufficient_evidence"])
def test_nothing_is_missing_after_the_three_steps(verdict: str) -> None:
    diagnosis = fault() if verdict == "fault" else other(verdict)
    assert ready().missing(diagnosis) == ""


def test_three_times_the_same_hypothesis_is_one() -> None:
    desk = Desk(*(hypothesis(n, "inventory") for n in (1, 2, 3)))
    assert "three hypotheses" in desk.missing(fault())
    kinds = ("config", "release", "resource")
    desk = Desk(
        *(hypothesis(n, "inventory", fault_type=k) for n, k in enumerate(kinds, 1))
    )
    assert "three hypotheses" not in desk.missing(fault())


def test_the_change_log_must_be_seen_whole_and_before_the_onset() -> None:
    desk = Desk(*THREE)
    desk.look_at_changes(service="inventory")
    assert "change log" in desk.missing(fault())
    desk = Desk(*THREE)
    desk.look_at_changes(window={**WINDOW, "start": "2026-12-21T10:06:00Z"})
    assert "change log" in desk.missing(fault())


def test_the_first_cause_must_be_the_favourite() -> None:
    assert "most confident open hypothesis" in ready().missing(fault("payment"))
    desk = ready()
    desk.update(*({**h, "status": "rejected"} for h in THREE))
    assert "most confident open hypothesis" in desk.missing(fault())


def disproves(
    tool: str, arguments: dict[str, Any], component: str = "inventory"
) -> bool:
    """Whether one call counts as a try to disprove the favourite."""
    desk = Desk(hypothesis(1, component, confidence=0.9), *THREE[1:])
    result = desk.toolbox.call(tool, arguments)
    assert not result.is_error, result.content
    return "disprove" not in desk.missing(fault(component))


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_metric", {"service": "inventory", **LATENCY}),
        ("search_logs", {"service": "inventory", "window": WINDOW}),
        ("find_traces", {"service": "inventory", "window": WINDOW, "kind": "error"}),
        ("get_workload_state", {"service": "inventory", "window": WINDOW}),
    ],
)
def test_a_measurement_of_the_favourite_could_disprove_it(
    tool: str, arguments: dict[str, Any]
) -> None:
    assert disproves(tool, arguments)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        # Another component.
        ("query_metric", {"service": "gateway", **LATENCY}),
        # Before the problem, so it can't say anything about it.
        ("query_metric", {"service": "inventory", **LATENCY, "window": BEFORE}),
        # Facts without a judgement.
        ("get_service_graph", {}),
        ("get_change_diff", {"change_id": "chg_b2"}),
        ("list_changes", {"window": WHOLE, "service": "inventory"}),
        # No data can't disprove anything.
        ("query_metric", {"service": "inventory", **LATENCY, "metric": "error_rate"}),
        # It doesn't say which component it is about.
        ("compare_services", {"metric": "latency_p95_ms", "window": WINDOW}),
        ("get_db_health", {"window": WINDOW}),
    ],
)
def test_other_calls_could_not(tool: str, arguments: dict[str, Any]) -> None:
    assert not disproves(tool, arguments)


def test_a_store_is_measured_through_its_health_or_its_callers() -> None:
    assert disproves("get_db_health", {"window": WINDOW}, "postgres")
    assert not disproves("get_db_health", {"window": WINDOW}, "redis")
    asks_checkout = {"service": "checkout", **LATENCY}
    assert disproves("query_metric", asks_checkout, "redis")
    assert not disproves("query_metric", asks_checkout, "postgres")


def test_a_query_from_before_the_hypothesis_does_not_count() -> None:
    desk = Desk()
    desk.toolbox.call("query_metric", {"service": "inventory", **LATENCY})
    desk.update(*THREE)
    assert "disprove" in desk.missing(fault())
    # Raising the confidence keeps the hypothesis. Changing what it says doesn't.
    desk.toolbox.call("search_logs", {"service": "inventory", "window": WINDOW})
    desk.update({**THREE[0], "confidence": 0.9})
    assert "disprove" not in desk.missing(fault())
    desk.update({**THREE[0], "fault_type": "release"})
    assert "disprove" in desk.missing(fault())
    assert desk.ledger.favourite is not None
    assert desk.ledger.favourite.component_id is ComponentId.INVENTORY
