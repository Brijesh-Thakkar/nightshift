"""B1 and B2 on small made-up bundles. These checks are not results."""

import ast
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from bundle_builder import (
    ALERT_SECOND,
    END_SECOND,
    FAULT_SECOND,
    STEP,
    BundleBuilder,
    Row,
    Shape,
    at,
    example,
    series,
    steady,
    step,
)

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Diagnosis, FaultCategory, Verdict
from nightshift_evals.baselines import BASELINES
from nightshift_telemetry.bundle import Bundle, open_bundle
from nightshift_telemetry.onset import estimate_onset

SOURCES = Path(__file__).resolve().parent.parent / (
    "packages/evals/src/nightshift_evals/baselines"
)
BOTH = pytest.mark.parametrize("name", ["b1-simple-rca", "b2-robust-scorer"])


def build(tmp_path: Path, metrics: list[Row], **changes: list[Row]) -> Path:
    builder = BundleBuilder(metrics=metrics)
    for name, rows in changes.items():
        setattr(builder, name, rows)
    return builder.write(tmp_path)


def diagnose(name: str, folder: Path) -> Diagnosis:
    with open_bundle(folder) as bundle:
        return BASELINES[name](bundle)


def ranking(diagnosis: Diagnosis) -> list[str]:
    return [cause.component_id.value for cause in diagnosis.root_causes]


def onset_of(folder: Path) -> tuple[float, bool]:
    with open_bundle(folder) as bundle:
        onset = estimate_onset(bundle)
    return onset.time - at(0).timestamp(), onset.found


def test_there_are_exactly_two_baselines() -> None:
    assert list(BASELINES) == ["b1-simple-rca", "b2-robust-scorer"]


@BOTH
def test_finds_the_loudest_service(name: str, tmp_path: Path) -> None:
    diagnosis = diagnose(name, example().write(tmp_path))
    assert diagnosis.verdict is Verdict.FAULT
    assert ranking(diagnosis)[0] == "inventory"
    assert len(diagnosis.root_causes) <= 3


@BOTH
def test_answer_claims_no_more_than_the_method_knows(name: str, tmp_path: Path) -> None:
    diagnosis = diagnose(name, example().write(tmp_path))
    assert Diagnosis.model_validate_json(diagnosis.model_dump_json(by_alias=True))
    assert {cause.fault_type for cause in diagnosis.root_causes} == {
        FaultCategory.OTHER
    }
    assert diagnosis.propagation == ()
    assert diagnosis.proposed_actions == ()
    assert sum(cause.confidence for cause in diagnosis.root_causes) <= 1 + 1e-9


@BOTH
def test_answer_is_the_same_every_time(name: str, tmp_path: Path) -> None:
    folder = example().write(tmp_path)
    assert diagnose(name, folder) == diagnose(name, folder)


@BOTH
@pytest.mark.parametrize("onset", ["2026-12-21T10:00:30Z", "2026-12-21T10:11:00Z"])
def test_label_and_its_onset_change_nothing(
    name: str, onset: str, tmp_path: Path
) -> None:
    folder = example().write(tmp_path)
    before = diagnose(name, folder)
    label = {"incident_id": "inc_0001", "faults": [{"onset": onset}]}
    (tmp_path / "labels").mkdir()
    (tmp_path / "labels" / "inc_0001.json").write_text(json.dumps(label))
    assert diagnose(name, folder) == before


def test_baselines_can_only_import_what_cannot_open_a_file() -> None:
    """They get an open bundle, and nothing that leads to a label or an onset."""
    allowed = {
        "collections",
        "collections.abc",
        "dataclasses",
        "datetime",
        "math",
        "numpy",
        "nightshift_core.components",
        "nightshift_core.diagnosis",
        "nightshift_telemetry.backend",
        "nightshift_telemetry.bundle",
        "nightshift_telemetry.onset",
        "nightshift_telemetry.ranking",
    }
    files = sorted(SOURCES.glob("*.py"))
    assert len(files) >= 3
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names = {node.module or ""}
            elif isinstance(node, ast.Name):
                assert node.id not in {"open", "__import__", "eval", "exec"}, path.name
                continue
            elif isinstance(node, ast.Attribute):
                assert node.attr not in {"_connection", "load", "fromfile", "loadtxt"}
                continue
            else:
                continue
            ours = {n for n in names if n.startswith("nightshift_evals.baselines")}
            assert names - ours <= allowed, path.name


# Onset


def test_onset_is_found_from_the_alert_time_alone(tmp_path: Path) -> None:
    time, found = onset_of(example().write(tmp_path))
    assert found
    assert abs(time - FAULT_SECOND) <= STEP


def test_onset_ignores_a_disturbance_that_healed(tmp_path: Path) -> None:
    def shape(second: int) -> float | None:
        disturbed = 210 <= second < 255
        return steady(500 if disturbed or second >= 330 else 100)(second)

    time, found = onset_of(build(tmp_path, series("gateway", "latency_p95_ms", shape)))
    assert (time, found) == (330, True)


def test_onset_looks_only_at_the_alerting_service(tmp_path: Path) -> None:
    metrics = [
        *series("cart", "cpu_percent", step(steady(10), steady(90), 200)),
        *series("gateway", "latency_p95_ms", step(steady(10), steady(90), 315)),
    ]
    assert onset_of(build(tmp_path, metrics)) == (315, True)


def test_onset_never_uses_data_from_after_the_alert(tmp_path: Path) -> None:
    late = step(steady(10), steady(90), ALERT_SECOND + STEP)
    time, found = onset_of(build(tmp_path, series("gateway", "latency_p95_ms", late)))
    assert (time, found) == (ALERT_SECOND - 60, False)


@pytest.mark.parametrize("metrics", [[], series("gateway", "x", lambda _: None)])
def test_unknown_onset_is_reported(tmp_path: Path, metrics: list[Row]) -> None:
    folder = build(tmp_path, metrics + series("cart", "cpu_percent", steady(5)))
    assert onset_of(folder) == (ALERT_SECOND - 60, False)
    diagnosis = diagnose("b2-robust-scorer", folder)
    assert any("onset" in text for text in diagnosis.unknowns)


# B1


def spans(service: str, slow: float) -> list[Row]:
    return [
        (f"t{s}", f"s{s}", None, service, "get", at(s), d, "ok")
        for s in range(0, END_SECOND, 5)
        for d in [slow if s >= FAULT_SECOND else 10.0]
    ]


def errors(service: str, count: int, severity: str = "ERROR") -> list[Row]:
    return [
        (at(FAULT_SECOND + 5 * n), service, severity, "t", {}, None)
        for n in range(count)
    ]


GATEWAY_FAILS = series("gateway", "latency_p95_ms", step(steady(100), steady(900)))


def test_b1_counts_metric_trace_and_log_alerts(tmp_path: Path) -> None:
    diagnosis = diagnose("b1-simple-rca", example().write(tmp_path))
    causes = {cause.component_id: cause for cause in diagnosis.root_causes}
    assert "4 of 6 alerts" in causes[ComponentId.INVENTORY].mechanism
    assert causes[ComponentId.INVENTORY].confidence == pytest.approx(4 / 6)
    assert "1 of 6 alerts" in causes[ComponentId.CHECKOUT].mechanism


@pytest.mark.parametrize(
    ("rows", "alerts"),
    [
        ({"traces": spans("cart", 29.0)}, False),
        ({"traces": spans("cart", 31.0)}, True),
        ({"logs": errors("cart", 9)}, False),
        ({"logs": errors("cart", 10)}, True),
        ({"logs": errors("cart", 20, "INFO")}, False),
    ],
)
def test_b1_thresholds(
    tmp_path: Path, rows: dict[str, list[Row]], alerts: bool
) -> None:
    diagnosis = diagnose("b1-simple-rca", build(tmp_path, GATEWAY_FAILS, **rows))
    assert ("cart" in ranking(diagnosis)) is alerts


def test_b1_metric_must_rise_above_three_sigma(tmp_path: Path) -> None:
    """The normal values are 9, 10 and 11, so the threshold is 10 + 3 * 0.816."""
    metrics = list(GATEWAY_FAILS)
    metrics += series("cart", "above", step(steady(10), steady(12.6, 0)))
    metrics += series("catalog", "below", step(steady(10), steady(12.3, 0)))
    metrics += series("payment", "drop", step(steady(10), steady(0, 0)))
    found = ranking(diagnose("b1-simple-rca", build(tmp_path, metrics)))
    assert sorted(found) == ["cart", "gateway"]


def test_b1_without_an_alert_reports_no_fault(tmp_path: Path) -> None:
    metrics = series("gateway", "cpu_percent", steady(10))
    diagnosis = diagnose("b1-simple-rca", build(tmp_path, metrics))
    assert diagnosis.verdict is Verdict.NO_FAULT


# B2


def test_b2_score_matches_the_formula(tmp_path: Path) -> None:
    """Normal values 9, 10, 11 in turn: median 10, quartiles 9 and 11, so IQR 2."""
    metrics = [
        *series("gateway", "latency_p95_ms", step(steady(10), steady(30, 0))),
        *series("cart", "cpu_percent", step(steady(10), steady(0, 0))),
    ]
    causes = diagnose("b2-robust-scorer", build(tmp_path, metrics)).root_causes
    assert [cause.component_id.value for cause in causes] == ["gateway", "cart"]
    assert "score 10," in causes[0].mechanism
    assert "score 5," in causes[1].mechanism, "a fall counts as much as a rise"


def test_b2_uses_only_data_from_before_the_onset_as_normal(tmp_path: Path) -> None:
    """With the fault's data in the normal part, the IQR would hide the change."""
    metrics = series("gateway", "latency_p95_ms", step(steady(10), steady(1000)))
    cause = diagnose("b2-robust-scorer", build(tmp_path, metrics)).root_causes[0]
    assert "score 495.5," in cause.mechanism


def test_b2_takes_the_best_metric_of_each_service(tmp_path: Path) -> None:
    metrics = list(GATEWAY_FAILS)
    for number in range(5):
        metrics += series("cart", f"m{number}", step(steady(10), steady(14, 0)))
    causes = diagnose("b2-robust-scorer", build(tmp_path, metrics)).root_causes
    assert [cause.component_id.value for cause in causes] == ["gateway", "cart"]


def test_b2_handles_an_iqr_of_zero_openly(tmp_path: Path) -> None:
    metrics = list(GATEWAY_FAILS)
    metrics += series("cart", "restarts", step(steady(0, 0), steady(7, 0)))
    metrics += series("catalog", "replicas", steady(3, 0))
    diagnosis = diagnose("b2-robust-scorer", build(tmp_path, metrics))
    assert ranking(diagnosis) == ["gateway", "cart"], "an unchanged metric scores 0"
    assert "score 7," in diagnosis.root_causes[1].mechanism
    assert any("2 series have an IQR of 0" in text for text in diagnosis.unknowns)


def gaps(shape: Shape, missing: Callable[[int], bool]) -> Shape:
    return lambda second: None if missing(second) else shape(second)


def test_b2_handles_missing_data_openly(tmp_path: Path) -> None:
    fails = step(steady(10), steady(5000))
    metrics = list(GATEWAY_FAILS)
    metrics += series("cart", "gone", gaps(fails, lambda s: s >= FAULT_SECOND))
    metrics += series("catalog", "new", gaps(fails, lambda s: s < FAULT_SECOND - 45))
    metrics += series("payment", "patchy", gaps(fails, lambda s: s % 30 == 0))
    metrics += series("redis", "nan", lambda _: float("nan"))
    diagnosis = diagnose("b2-robust-scorer", build(tmp_path, metrics))
    assert ranking(diagnosis) == ["payment", "gateway"]
    assert any("3 series have too little data" in text for text in diagnosis.unknowns)


@BOTH
def test_no_metrics_at_all_is_insufficient_evidence(name: str, tmp_path: Path) -> None:
    diagnosis = diagnose(name, build(tmp_path, []))
    assert diagnosis.verdict is Verdict.INSUFFICIENT_EVIDENCE


@BOTH
def test_ties_follow_the_component_list(name: str, tmp_path: Path) -> None:
    metrics = []
    for service in ("payment", "cart", "gateway", "catalog"):
        metrics += series(service, "x", step(steady(10), steady(50, 0)))
    found = ranking(diagnose(name, build(tmp_path, metrics)))
    assert found == ["gateway", "catalog", "cart"]


def test_extreme_values_do_not_break_the_answer(tmp_path: Path) -> None:
    metrics = [*GATEWAY_FAILS, *series("cart", "x", step(steady(1), lambda _: 1e308))]
    assert ranking(diagnose("b2-robust-scorer", build(tmp_path, metrics)))[0] == "cart"


def test_bundle_type_offers_no_folder() -> None:
    assert set(Bundle.__dataclass_fields__) == {"manifest", "alert", "_connection"}
