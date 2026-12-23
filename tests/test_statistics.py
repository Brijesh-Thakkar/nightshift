"""The statistics are checked on cases with a known answer (PRD section 8.5)."""

import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scoring_cases import INCIDENTS, INVENTORY, RUNS, answer, incident, run

from nightshift_evals.scoring import Metric, ScoredRun, score
from nightshift_evals.statistics import (
    Interval,
    StatisticsError,
    bootstrap_interval,
    holm,
    paired_permutation_test,
)

RIGHT = answer([("inventory", "release", 0.9)])
WRONG = answer([("redis", "resource", 0.9)])


def scored(outcomes: list[list[bool]]) -> list[ScoredRun]:
    """Score made-up runs. Each inner list has the seeds of one incident."""
    return score(
        [incident(case, *INVENTORY) for case, _ in enumerate(outcomes)],
        [
            run(case, RIGHT if right else WRONG, seed=seed)
            for case, seeds in enumerate(outcomes)
            for seed, right in enumerate(seeds)
        ],
    )


def interval(runs: list[ScoredRun], metric: Metric = Metric.AC1) -> Interval:
    found = bootstrap_interval(runs, metric)
    assert found is not None
    return found


def test_interval_matches_the_known_binomial_width() -> None:
    """PRD section 8.5: with 80 incidents, 70% has an interval of about ±10 points."""
    found = interval(scored([[case < 56] for case in range(80)]))
    half_width = 1.96 * math.sqrt(0.7 * 0.3 / 80)
    assert found.low == pytest.approx(0.7 - half_width, abs=0.015)
    assert found.high == pytest.approx(0.7 + half_width, abs=0.015)


def test_identical_seeds_do_not_narrow_the_interval() -> None:
    """Repeating a run adds no information about other incidents.

    Drawing runs instead of incidents would make this interval 1.7 times too narrow.
    """
    once = interval(scored([[case < 28] for case in range(40)]))
    three_times = interval(scored([[case < 28] * 3 for case in range(40)]))
    assert three_times == once


def test_seeds_that_differ_within_an_incident_stay_together() -> None:
    """Every incident scores exactly 1/2, so incidents don't vary at all."""
    found = interval(scored([[True, False]] * 30))
    assert (found.low, found.high) == (0.5, 0.5)


def test_interval_is_the_same_every_time() -> None:
    runs = scored([[case % 3 == 0] for case in range(20)])
    assert interval(runs) == interval(runs) == interval(runs[::-1])


def test_ratio_metrics_use_a_changing_denominator() -> None:
    runs = score(INCIDENTS, RUNS)
    found = interval(runs, Metric.UNGROUNDED)
    assert 0 <= found.low <= 1 / 5 <= found.high <= 1


def test_every_incident_is_drawn_also_where_the_metric_does_not_count() -> None:
    """The number of correct answers is itself uncertain, which widens the interval.

    Ten correct answers, five of them grounded, plus thirty wrong ones.
    """
    path = INVENTORY[1][0]
    outputs = [answer([("inventory", "release", 0.9)], path)] * 5 + [RIGHT] * 5
    cases = range(40)
    everything = score(
        [incident(case, *INVENTORY) for case in cases],
        [run(case, (outputs + [WRONG] * 30)[case]) for case in cases],
    )
    whole = interval(everything, Metric.UNGROUNDED)
    correct_only = interval(everything[:10], Metric.UNGROUNDED)
    assert correct_only == Interval(0.2, 0.8)
    assert whole.high - whole.low > 0.61


def test_nothing_to_measure_has_no_interval() -> None:
    runs = scored([[True], [False]])
    assert bootstrap_interval(runs, Metric.FALSE_ALARM) is None
    assert bootstrap_interval([], Metric.AC1) is None


def test_permutation_test_matches_the_exact_answer() -> None:
    """Five wins in five: only all plus or all minus is as extreme, so p = 2/32."""
    better = scored([[True]] * 5)
    worse = scored([[False]] * 5)
    result = paired_permutation_test(better, worse, Metric.AC1)
    assert result.difference == 1.0
    assert result.p_value == pytest.approx(2 / 32)
    reverse = paired_permutation_test(worse, better, Metric.AC1)
    assert reverse.difference == -1.0
    assert reverse.p_value == result.p_value


def test_permutation_test_matches_the_sign_test() -> None:
    """Eight wins and two losses: 2 * P(X >= 8) with X ~ B(10, 1/2), plus 20 ties."""
    a = scored([[case < 8 or case >= 10] for case in range(30)])
    b = scored([[case >= 8] for case in range(30)])
    expected = 2 * sum(math.comb(10, k) for k in (8, 9, 10)) / 2**10
    result = paired_permutation_test(a, b, Metric.AC1)
    assert result.p_value == pytest.approx(expected)
    assert result.incidents == 30


def test_large_permutation_test_is_close_to_the_sign_test() -> None:
    a = scored([[case < 25] for case in range(40)])
    b = scored([[case >= 25] for case in range(40)])
    expected = 2 * sum(math.comb(40, k) for k in range(25, 41)) / 2**40
    result = paired_permutation_test(a, b, Metric.AC1)
    assert result.p_value == pytest.approx(expected, abs=0.01)
    assert paired_permutation_test(a, b, Metric.AC1) == result


def test_same_answers_give_no_evidence() -> None:
    runs = scored([[True], [False], [True]])
    result = paired_permutation_test(runs, runs, Metric.AC1)
    assert (result.difference, result.p_value) == (0.0, 1.0)


def test_comparison_needs_the_same_incidents() -> None:
    with pytest.raises(StatisticsError, match="same incidents"):
        paired_permutation_test(scored([[True]] * 3), scored([[True]] * 4), Metric.AC1)


def test_comparison_refuses_a_metric_with_a_changing_denominator() -> None:
    a, b = scored([[True], [True]]), scored([[True], [False]])
    with pytest.raises(StatisticsError, match="same incidents"):
        paired_permutation_test(a, b, Metric.UNGROUNDED)


def test_comparison_may_use_different_seeds() -> None:
    a, b = scored([[True, False, True]] * 4), scored([[False]] * 4)
    assert paired_permutation_test(a, b, Metric.AC1).difference == pytest.approx(2 / 3)


def test_permutation_test_rarely_finds_a_difference_that_is_not_there() -> None:
    """Under the null hypothesis, p <= 0.05 happens in about 5% of cases or fewer."""
    random = np.random.default_rng(1)
    hits = 0
    for _ in range(200):
        a, b = (
            scored([[bool(value)] for value in random.random(12) < 0.5])
            for _ in range(2)
        )
        hits += paired_permutation_test(a, b, Metric.AC1).p_value <= 0.05
    assert hits <= 20


def test_holm_matches_a_known_example() -> None:
    """0.01 * 4, 0.02 * 3 (raised to 0.06), 0.03 * 2, then 0.04 may not go below."""
    assert holm([0.04, 0.01, 0.03, 0.02]) == pytest.approx([0.06, 0.04, 0.06, 0.06])
    assert holm([0.6, 0.7]) == [1.0, 1.0]
    assert holm([0.03]) == [0.03]
    assert holm([]) == []


@settings(max_examples=50)
@given(st.lists(st.floats(min_value=0, max_value=1), max_size=8))
def test_holm_never_lowers_a_p_value(values: list[float]) -> None:
    adjusted = holm(values)
    assert all(old <= new <= 1 for old, new in zip(values, adjusted, strict=True))
    order = sorted(range(len(values)), key=lambda index: values[index])
    assert [adjusted[i] for i in order] == sorted(adjusted)


@settings(max_examples=25, deadline=None)
@given(st.lists(st.booleans(), min_size=1, max_size=15))
def test_interval_stays_between_0_and_1(outcomes: list[bool]) -> None:
    found = interval(scored([[right] for right in outcomes]))
    assert 0 <= found.low <= found.high <= 1
