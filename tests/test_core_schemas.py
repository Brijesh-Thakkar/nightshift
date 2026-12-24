"""The incident and diagnosis schemas from PRD Appendix A and section 5.5."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from nightshift_core.alert import Alert
from nightshift_core.components import SERVICES, ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory
from nightshift_core.label import Label
from nightshift_core.manifest import Manifest
from nightshift_core.model import StrictModel

type Json = dict[str, Any]


def diagnosis() -> Json:
    return {
        "schema_version": "1.0",
        "verdict": "fault",
        "root_causes": [
            {
                "rank": 1,
                "component_id": "inventory",
                "component_kind": "service",
                "fault_type": "release",
                "mechanism": "One query per item.",
                "onset": "2026-12-21T10:05:00Z",
                "confidence": 0.82,
                "evidence_ids": ["ev_014", "ev_019"],
            }
        ],
        "propagation": [
            {
                "from": "inventory",
                "to": "checkout",
                "relation": "calls",
                "evidence_ids": ["ev_021"],
            }
        ],
        "rejected_hypotheses": [
            {"component_id": "payment", "reason": "Flat.", "evidence_ids": ["ev_009"]}
        ],
        "proposed_actions": [
            {
                "action": "rollback_deployment",
                "args": {"service": "inventory", "revision": 6},
            }
        ],
        "unknowns": ["Why it was deployed."],
    }


def label() -> Json:
    return {
        "incident_id": "inc_0001",
        "kind": "single",
        "faults": [
            {
                "fault_id": "F14",
                "component_id": "inventory",
                "onset": "2026-12-21T10:05:00Z",
                "severity": 0.6,
            }
        ],
        "paths": [["inventory", "checkout", "gateway"]],
        "accepted_actions": [
            {"action": "rollback_deployment", "args": {"service": "inventory"}}
        ],
        "decoy_change_ids": ["chg_a1"],
        "impact": {
            "success_drop_points": 7.4,
            "p95_ratio": 3.1,
            "notification_drop_points": 0.5,
        },
        "seed": 1234,
    }


def alert() -> Json:
    return {
        "schema_version": "1.0",
        "incident_id": "inc_0001",
        "objective": "checkout_success",
        "service": "gateway",
        "fired_at": "2026-12-21T10:07:00Z",
        "observed": 91.5,
        "target": 99.0,
        "summary": "Checkout success is below its objective.",
    }


def manifest() -> Json:
    entry = {"sha256": "ab" * 32, "size_bytes": 10}
    names = ["alert.json", "metrics", "logs", "traces", "changes", "k8s", "recovery"]
    files = [name if "." in name else f"{name}.parquet" for name in names]
    return {
        "schema_version": "1.0",
        "incident_id": "inc_0001",
        "window": {"start": "2026-12-21T10:00:00Z", "end": "2026-12-21T10:12:00Z"},
        "services": ["gateway", "checkout"],
        "files": {name: dict(entry) for name in files},
    }


VALID: list[tuple[type[StrictModel], Callable[[], Json]]] = [
    (Diagnosis, diagnosis),
    (Label, label),
    (Alert, alert),
    (Manifest, manifest),
]


def parse[M: StrictModel](model: type[M], data: Json) -> M:
    return model.model_validate_json(json.dumps(data))


def change(data: Json, path: str, value: object) -> Json:
    """Set one value, at a path such as `root_causes.0.rank`."""
    target: Any = data
    *parents, last = path.split(".")
    for key in parents:
        target = target[int(key)] if isinstance(target, list) else target[key]
    target[int(last) if isinstance(target, list) else last] = value
    return data


def test_components_are_the_seven_services_and_three_dependencies() -> None:
    assert [service.value for service in SERVICES] == [
        "gateway",
        "catalog",
        "cart",
        "checkout",
        "inventory",
        "payment",
        "notifier",
    ]
    assert {component.value for component in ComponentId} - set(SERVICES) == {
        "postgres",
        "redis",
        "payment-provider",
    }


def test_fault_types_are_broad_and_include_other() -> None:
    assert {category.value for category in FaultCategory} == {
        "resource",
        "network",
        "config",
        "release",
        "data",
        "kubernetes",
        "external",
        "other",
    }


@pytest.mark.parametrize(("model", "build"), VALID)
def test_valid_document_survives_a_round_trip(
    model: type[StrictModel], build: Callable[[], Json]
) -> None:
    parsed = parse(model, build())
    text = parsed.model_dump_json(by_alias=True)
    assert model.model_validate_json(text) == parsed
    assert json.loads(text) == build()


@pytest.mark.parametrize(("model", "build"), VALID)
def test_unknown_field_is_refused(
    model: type[StrictModel], build: Callable[[], Json]
) -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        parse(model, build() | {"hint": "x"})


@pytest.mark.parametrize(("model", "build"), VALID)
def test_every_field_is_required(
    model: type[StrictModel], build: Callable[[], Json]
) -> None:
    for field in build():
        data = build()
        del data[field]
        with pytest.raises(ValidationError, match="Field required"):
            parse(model, data)


CAUSE = diagnosis()["root_causes"][0]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("schema_version", "2.0"),
        ("verdict", "maybe"),
        ("root_causes", []),
        ("root_causes", [CAUSE | {"rank": rank} for rank in range(1, 7)]),
        ("root_causes", [CAUSE, CAUSE]),
        ("root_causes", [CAUSE, CAUSE | {"rank": 2}]),
        ("root_causes.0.rank", 2),
        ("root_causes.0.rank", "1"),
        ("root_causes.0.component_id", "billing"),
        ("root_causes.0.fault_type", "F14"),
        ("root_causes.0.mechanism", "x" * 401),
        ("root_causes.0.mechanism", ""),
        ("root_causes.0.onset", "2026-12-21T10:05:00"),
        ("root_causes.0.onset", "2026-12-21T10:05:00+05:30"),
        ("root_causes.0.onset", 1797847500),
        ("root_causes.0.confidence", 1.01),
        ("root_causes.0.confidence", -0.01),
        ("root_causes.0.confidence", float("nan")),
        ("root_causes.0.evidence_ids", ["14"]),
        ("root_causes.0.evidence_ids", [f"ev_{n:03}" for n in range(21)]),
        ("propagation.0.evidence_ids", []),
        ("propagation.0.to", "inventory"),
        ("propagation.0.relation", "breaks"),
        ("rejected_hypotheses.0.reason", "x" * 401),
        ("proposed_actions.0.action", "delete_everything"),
        ("proposed_actions.0.args", {"Bad Key": 1}),
        ("proposed_actions.0.args", {"a": {"nested": 1}}),
        ("proposed_actions.0.args", {f"a{n}": n for n in range(7)}),
        ("proposed_actions.0.args", {"a": "x" * 401}),
        ("unknowns", ["x"] * 11),
        ("unknowns", ["x" * 401]),
    ],
)
def test_bad_diagnosis_is_refused(path: str, value: object) -> None:
    with pytest.raises(ValidationError):
        parse(Diagnosis, change(diagnosis(), path, value))


@pytest.mark.parametrize("verdict", ["no_fault", "insufficient_evidence"])
def test_only_a_fault_verdict_names_a_cause_or_a_path(verdict: str) -> None:
    empty: Json = {"root_causes": [], "propagation": [], "proposed_actions": []}
    parse(Diagnosis, diagnosis() | empty | {"verdict": verdict})
    for field in ("root_causes", "propagation"):
        data = diagnosis() | empty | {"verdict": verdict}
        data[field] = diagnosis()[field]
        with pytest.raises(ValidationError, match="only a fault verdict"):
            parse(Diagnosis, data)


FAULT = label()["faults"][0]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("incident_id", "../../etc"),
        ("incident_id", "inc_"),
        ("kind", "double"),
        ("kind", "compound"),
        ("kind", "no_fault"),
        ("faults", []),
        ("faults", [FAULT, FAULT]),
        ("faults.0.fault_id", "F25"),
        ("faults.0.fault_id", "F00"),
        ("faults.0.severity", 1.5),
        ("faults.0.onset", "2026-12-21T10:05:00"),
        ("paths", []),
        ("paths", [[]]),
        ("paths", [["checkout", "gateway"]]),
        ("paths", [["inventory", "checkout", "inventory"]]),
        ("decoy_change_ids", ["a1"]),
        ("impact", None),
        ("impact.p95_ratio", -1.0),
        ("seed", -1),
    ],
)
def test_bad_label_is_refused(path: str, value: object) -> None:
    with pytest.raises(ValidationError):
        parse(Label, change(label(), path, value))


def test_compound_label_needs_a_path_from_every_fault() -> None:
    faults = [FAULT, FAULT | {"component_id": "redis", "fault_id": "F03"}]
    data = label() | {"kind": "compound", "faults": faults}
    with pytest.raises(ValidationError, match="path"):
        parse(Label, data)
    parse(Label, data | {"paths": [*label()["paths"], ["redis", "cart", "gateway"]]})


def test_no_fault_label_has_no_fault_path_or_impact() -> None:
    empty: Json = {"kind": "no_fault", "faults": [], "paths": [], "impact": None}
    parse(Label, label() | empty)
    for field in ("faults", "paths", "impact"):
        with pytest.raises(ValidationError):
            parse(Label, label() | empty | {field: label()[field]})


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("incident_id", "inc_A"),
        ("objective", "vibes"),
        ("service", "billing"),
        ("fired_at", "yesterday"),
        ("observed", float("inf")),
        ("summary", "x" * 401),
    ],
)
def test_bad_alert_is_refused(path: str, value: object) -> None:
    with pytest.raises(ValidationError):
        parse(Alert, change(alert(), path, value))


FILES = manifest()["files"]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("schema_version", "0.9"),
        ("window.end", "2026-12-21T10:00:00Z"),
        ("window.end", "2026-12-21T13:00:00Z"),
        ("services", []),
        ("services", ["gateway", "gateway"]),
        ("services", ["postgres"]),
        ("files", {}),
        ("files", FILES | {"notes.txt": FILES["alert.json"]}),
        ("files", {k: v for k, v in FILES.items() if k != "recovery.parquet"}),
        ("files.alert.json", None),
        ("files", FILES | {"alert.json": {"sha256": "AB" * 32, "size_bytes": 10}}),
        ("files", FILES | {"alert.json": {"sha256": "ab" * 32, "size_bytes": 0}}),
    ],
)
def test_bad_manifest_is_refused(path: str, value: object) -> None:
    if path == "files.alert.json":
        data = manifest()
        data["files"]["alert.json"] = value
    else:
        data = change(manifest(), path, value)
    with pytest.raises(ValidationError):
        parse(Manifest, data)


def test_models_cannot_be_changed_after_validation() -> None:
    parsed = parse(Alert, alert())
    with pytest.raises(ValidationError, match="frozen"):
        parsed.summary = "changed"  # type: ignore[misc]
