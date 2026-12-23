"""Scoring follows docs/scoring.md exactly: the tables are read from that file."""

import re
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from random import Random

import pytest
from hypothesis import given
from hypothesis import strategies as st
from scoring_cases import (
    INCIDENTS,
    INVENTORY,
    RUNS,
    answer,
    incident,
    run,
)

from nightshift_evals.fault_catalogue import FAULTS
from nightshift_evals.runs import Outcome, Run, Stop
from nightshift_evals.scoring import (
    GROUPS,
    Metric,
    ScoredRun,
    ScoringError,
    groups_of,
    in_group,
    quantiles,
    rate,
    risk_coverage,
    score,
    total,
)

ROOT = Path(__file__).resolve().parent.parent


def table(heading: str) -> list[dict[str, str]]:
    """Return the first table under a heading of docs/scoring.md."""
    text = (ROOT / "docs" / "scoring.md").read_text(encoding="utf-8")
    section = text.partition(f"\n### {heading}\n")[2].partition("\n#")[0]
    lines = [line for line in section.splitlines() if line.startswith("|")]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    assert len(rows) > 2, f"no table under {heading}"
    return [dict(zip(rows[0], row, strict=True)) for row in rows[2:]]


SCORED = score(INCIDENTS, RUNS)


def test_the_document_has_ten_cases_and_every_metric() -> None:
    rows = table("Each case by hand")
    assert [row["Case"] for row in rows] == [str(n) for n in range(1, 11)]
    assert set(rows[0]) - {"Case"} == {metric.value for metric in Metric}


@pytest.mark.parametrize("case", range(1, 11))
def test_each_case_matches_the_document(case: int) -> None:
    row = table("Each case by hand")[case - 1]
    for metric in Metric:
        value, count = total([SCORED[case - 1]], metric)
        if row[metric.value] == "-":
            assert count == 0, metric
        else:
            assert count == 1, metric
            assert value == pytest.approx(float(row[metric.value])), metric


@pytest.mark.parametrize("row", table("Totals"), ids=lambda row: row["Group"])
def test_totals_match_the_document(row: dict[str, str]) -> None:
    runs = in_group(SCORED, row["Group"])
    for metric in Metric:
        value, count = total(runs, metric)
        if row[metric.value] == "-":
            assert (value, count) == (0, 0), metric
            assert rate(runs, metric) is None, metric
        else:
            by_hand, _, out_of = row[metric.value].partition("/")
            assert count == int(out_of), metric
            assert value == pytest.approx(float(by_hand)), metric
            assert rate(runs, metric) == pytest.approx(float(by_hand) / count)


def test_the_document_lists_every_family_and_both_type_groups() -> None:
    listed = {row["Group"] for row in table("Totals")}
    assert {name for name in GROUPS if not name.startswith("kind")} == listed


def test_risk_coverage_curve_matches_the_document() -> None:
    curve = risk_coverage(SCORED)
    assert curve is not None
    rows = table("Risk-coverage curve")
    assert len(curve) == len(rows)
    for point, row in zip(curve, rows, strict=True):
        assert point.confidence == float(row["Confidence at least"])
        assert point.coverage == pytest.approx(float(Fraction(row["Coverage"])))
        assert point.risk == pytest.approx(float(Fraction(row["Risk"])))


def test_cost_matches_the_document() -> None:
    cost = quantiles([run.usage.cost_usd for run in SCORED])
    assert cost is not None
    assert cost.median == pytest.approx(0.055)
    assert cost.p95 == pytest.approx(0.10)
    assert cost.measured == 10


def test_nothing_measured_is_not_available() -> None:
    assert quantiles([None, None]) is None
    some = quantiles([None, 2.0])
    assert some is not None
    assert (some.median, some.p95, some.measured) == (2.0, 2.0, 1)
    assert rate([], Metric.AC1) is None


FAILURES = [
    (Stop.REFUSAL, None, Outcome.REFUSAL),
    (Stop.PROVIDER_ERROR, None, Outcome.PROVIDER_ERROR),
    (Stop.BUDGET_EXHAUSTED, None, Outcome.BUDGET_EXHAUSTED),
    (Stop.ANSWERED, None, Outcome.INVALID_OUTPUT),
    (Stop.ANSWERED, "I think it is redis.", Outcome.INVALID_OUTPUT),
    (Stop.ANSWERED, "{}", Outcome.INVALID_OUTPUT),
    (Stop.ANSWERED, answer([], verdict="insufficient_evidence"), Outcome.ANSWERED),
    # A run over its budget failed, even if it left a good answer behind.
    (
        Stop.BUDGET_EXHAUSTED,
        answer([("inventory", "release", 0.9)], INVENTORY[1][0]),
        Outcome.BUDGET_EXHAUSTED,
    ),
]


@pytest.mark.parametrize(("stop", "output", "outcome"), FAILURES)
def test_failed_runs_count_as_wrong(
    stop: Stop, output: str | None, outcome: Outcome
) -> None:
    right = run(1, answer([("inventory", "release", 0.9)], INVENTORY[1][0]))
    incidents = [incident(1, *INVENTORY), incident(2, *INVENTORY), incident(6, [], [])]
    scored = score(incidents, [right, run(2, output, stop), run(6, output, stop)])
    assert [item.outcome for item in scored[1:]] == [outcome, outcome]
    for metric in (Metric.AC1, Metric.AC3, Metric.EXACT, Metric.REACHABLE):
        assert total(scored, metric) == (1, 2), metric
    assert total(scored, Metric.OVERALL) == (1, 3)
    assert total(scored, Metric.FALSE_ALARM) == (0, 1)


def test_missing_extra_and_repeated_runs_are_refused() -> None:
    for runs in (RUNS[:-1], [*RUNS, RUNS[0]], [*RUNS, run(11, None)]):
        with pytest.raises(ScoringError):
            score(INCIDENTS, runs)
    second_seed = [run(1, None, seed=1)]
    with pytest.raises(ScoringError, match="seed"):
        score(INCIDENTS, [*RUNS, *second_seed])
    with pytest.raises(ScoringError):
        score([*INCIDENTS, INCIDENTS[0]], RUNS)


def test_all_seeds_are_counted() -> None:
    again = [item.model_copy(update={"seed": 1}) for item in RUNS]
    assert total(score(INCIDENTS, RUNS + again), Metric.AC1) == (10, 16)


def test_path_must_start_at_the_named_root_and_follow_the_direction() -> None:
    cases = {
        ("gateway", "checkout", "inventory"): 0,
        ("inventory", "gateway"): 0,
        ("redis", "cart", "gateway"): 0,
        ("inventory", "checkout", "gateway", "notifier"): 1,
    }
    for path, reached in cases.items():
        output = answer([("inventory", "release", 0.9)], list(path))
        scored = score([incident(1, *INVENTORY)], [run(1, output)])
        assert total(scored, Metric.REACHABLE) == (reached, 1), path
        assert total(scored, Metric.UNGROUNDED) == (1 - reached, 1), path


def test_labelled_path_must_end_at_the_alerting_service() -> None:
    elsewhere = incident(1, [("F14", "inventory")], [["inventory", "checkout"]])
    output = answer([("inventory", "release", 0.9)], ["inventory", "checkout"])
    assert total(score([elsewhere], [run(1, output)]), Metric.UNGROUNDED) == (1, 1)


def test_baseline_scores_are_not_probabilities() -> None:
    scored = score(INCIDENTS, RUNS, confidence_is_probability=False)
    assert rate(scored, Metric.BRIER) is None
    assert risk_coverage(scored) is None
    assert total(scored, Metric.AC1) == (5, 8)


def test_catalogue_matches_the_prd() -> None:
    text = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    found = re.findall(r"^\| (F\d\d)(†?) \| (\w+) \|", text, re.MULTILINE)
    assert len(found) == 24
    assert {
        (fault_id, held_out == "†", family.lower())
        for fault_id, held_out, family in found
    } == {(item.fault_id, item.held_out, item.family.value) for item in FAULTS.values()}


def test_every_family_has_a_seen_type() -> None:
    """Otherwise the category list would show the agent what is held out."""
    families = {item.family for item in FAULTS.values()}
    assert {i.family for i in FAULTS.values() if not i.held_out} == families


def test_compound_incident_with_one_held_out_fault_is_held_out() -> None:
    mixed = incident(
        1,
        [("F18", "postgres"), ("F03", "redis")],
        [["postgres", "gateway"], ["redis", "gateway"]],
    )
    assert groups_of(mixed.label) == {
        "all",
        "family: data",
        "family: resource",
        "types: held out",
        "kind: compound",
    }


OUTPUTS = [item.raw_output for item in RUNS] + ["", "{}"]
any_runs = st.lists(
    st.tuples(st.sampled_from(OUTPUTS), st.sampled_from(Stop)), min_size=10, max_size=10
).map(
    lambda choices: [
        run(case, output, stop) for case, (output, stop) in enumerate(choices, 1)
    ]
)


@given(any_runs)
def test_scores_stay_between_0_and_1(runs: list[Run]) -> None:
    scored = score(INCIDENTS, runs)
    for group in GROUPS:
        for metric in Metric:
            value = rate(in_group(scored, group), metric)
            assert value is None or 0 <= value <= 1
    points = risk_coverage(scored) or []
    assert all(0 <= p.risk <= 1 and 0 < p.coverage <= 1 for p in points)
    assert all(a.coverage < b.coverage for a, b in pairwise(points))


@given(any_runs, st.randoms(use_true_random=False))
def test_order_does_not_matter(runs: list[Run], random: Random) -> None:
    def results(scored: list[ScoredRun]) -> list[tuple[float, int]]:
        return [total(in_group(scored, g), m) for g in GROUPS for m in Metric]

    expected = results(score(INCIDENTS, runs))
    incidents = list(INCIDENTS)
    random.shuffle(incidents)
    random.shuffle(runs)
    assert results(score(incidents, runs)) == expected


@given(any_runs, st.sampled_from(FAILURES))
def test_a_wrong_answer_never_raises_ac1(
    runs: list[Run], failure: tuple[Stop, str | None, Outcome]
) -> None:
    before = rate(score(INCIDENTS, runs), Metric.AC1)
    stop, output, _ = failure
    more = [*INCIDENTS, incident(11, *INVENTORY)]
    after = rate(score(more, [*runs, run(11, output, stop)]), Metric.AC1)
    assert before is not None
    assert after is not None
    assert after <= before
