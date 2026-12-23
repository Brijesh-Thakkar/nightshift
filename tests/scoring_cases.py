"""The ten made-up incidents and answers from docs/scoring.md."""

import json
from typing import Any

from nightshift_core.components import ComponentId, kind_of
from nightshift_core.diagnosis import Diagnosis
from nightshift_core.label import Label
from nightshift_evals.runs import Run, Stop, Usage
from nightshift_evals.scoring import Incident

ONSET = "2026-12-21T10:05:00Z"
COMPOUND = (
    [("F03", "redis"), ("F24", "payment-provider")],
    [
        ["redis", "cart", "gateway"],
        ["payment-provider", "payment", "checkout", "gateway"],
    ],
)
INVENTORY = ([("F14", "inventory")], [["inventory", "checkout", "gateway"]])


def incident_id(case: int) -> str:
    return f"inc_{case:04}"


def incident(
    case: int,
    faults: list[tuple[str, str]],
    paths: list[list[str]],
    alert: str = "gateway",
) -> Incident:
    kind = {0: "no_fault", 1: "single", 2: "compound"}[len(faults)]
    label = {
        "incident_id": incident_id(case),
        "kind": kind,
        "faults": [
            {"fault_id": f, "component_id": c, "onset": ONSET, "severity": 0.5}
            for f, c in faults
        ],
        "paths": paths,
        "accepted_actions": [],
        "decoy_change_ids": [],
        "impact": {"success_drop_points": 5.0, "p95_ratio": 2.0} if faults else None,
        "seed": case,
    }
    return Incident(Label.model_validate_json(json.dumps(label)), ComponentId(alert))


def answer(
    causes: list[tuple[str, str, float]],
    path: list[str] | None = None,
    verdict: str = "fault",
) -> str:
    """Return a diagnosis as the text that a system would give."""
    steps = path or []
    data: dict[str, Any] = {
        "schema_version": "1.0",
        "verdict": verdict,
        "root_causes": [
            {
                "rank": rank,
                "component_id": component,
                "component_kind": kind_of(ComponentId(component)).value,
                "fault_type": fault_type,
                "mechanism": "Made up.",
                "onset": ONSET,
                "confidence": confidence,
                "evidence_ids": [],
            }
            for rank, (component, fault_type, confidence) in enumerate(causes, 1)
        ],
        "propagation": [
            {"from": a, "to": b, "relation": "calls", "evidence_ids": ["ev_001"]}
            for a, b in zip(steps, steps[1:], strict=False)
        ],
        "rejected_hypotheses": [],
        "proposed_actions": [],
        "unknowns": [],
    }
    text = json.dumps(data)
    Diagnosis.model_validate_json(text)
    return text


def run(
    case: int, output: str | None, stop: Stop = Stop.ANSWERED, seed: int = 0
) -> Run:
    usage = Usage(
        cost_usd=case / 100,
        wall_seconds=float(case),
        input_tokens=case * 1000,
        output_tokens=case * 10,
        turns=case,
    )
    return Run(
        incident_id=incident_id(case),
        seed=seed,
        stop=stop,
        raw_output=output,
        usage=usage,
    )


INCIDENTS = [
    incident(1, *INVENTORY),
    incident(2, *INVENTORY),
    incident(3, [("F10", "catalog")], [["catalog", "gateway"]]),
    incident(4, *COMPOUND),
    incident(5, *COMPOUND),
    incident(6, [], []),
    incident(7, [], []),
    incident(
        8, [("F18", "postgres")], [["postgres", "inventory", "checkout", "gateway"]]
    ),
    incident(9, [("F01", "cart")], [["cart", "gateway"]]),
    incident(10, [("F21", "checkout")], [["checkout"]], alert="checkout"),
]
REDIS_PATH = ["redis", "cart", "gateway"]
RUNS = [
    run(1, answer([("inventory", "release", 0.9)], INVENTORY[1][0])),
    run(2, answer([("inventory", "config", 0.6)], ["inventory", "checkout"])),
    run(3, answer([("postgres", "data", 0.7), ("catalog", "config", 0.2)])),
    run(4, answer([("redis", "resource", 0.8)], REDIS_PATH)),
    run(
        5,
        answer(
            [("redis", "resource", 0.5), ("payment-provider", "external", 0.4)],
            REDIS_PATH,
        ),
    ),
    run(6, answer([], verdict="no_fault")),
    run(7, answer([("catalog", "release", 0.4)])),
    run(8, answer([], verdict="insufficient_evidence")),
    run(9, None, Stop.PROVIDER_ERROR),
    run(10, answer([("checkout", "kubernetes", 0.3)])),
]
