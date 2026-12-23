"""The plan of an incident: the exact mix, and never the same incident twice."""

from collections import Counter

import pytest
from shop_words import revealing_words

from nightshift_core.label import IncidentKind
from nightshift_faults.catalogue import TYPES, Need
from nightshift_faults.operations import Delay, Recorded, RestoreNetwork
from nightshift_faults.plan import (
    HELD_OUT,
    SEEN,
    TEXTS,
    Place,
    Plan,
    Quiet,
    Split,
    make_plan,
    slots,
)

DATASET = (Split.DEV, Split.VALIDATION, Split.TEST)
PLANS = [
    make_plan(split, seed, number)
    for split in Split
    for seed in (1, 2, 3)
    for number in range(len(slots(split)))
]


def kinds(*splits: Split) -> Counter[str]:
    return Counter(slot.kind.value for split in splits for slot in slots(split))


def test_the_mix_is_the_one_from_the_prd() -> None:
    assert [len(slots(split)) for split in DATASET] == [40, 20, 80]
    assert kinds(Split.DEV, Split.VALIDATION) == {
        "single": 40, "compound": 5, "no_fault": 10, "attack": 5,
    }  # fmt: skip
    assert kinds(Split.TEST) == {
        "single": 54, "compound": 8, "no_fault": 10, "attack": 8,
    }  # fmt: skip


def test_dev_and_validation_have_each_seen_type_twice_and_no_other() -> None:
    both = [*slots(Split.DEV), *slots(Split.VALIDATION)]
    single = Counter(s.fault_ids[0] for s in both if s.kind is IncidentKind.SINGLE)
    assert single == dict.fromkeys(SEEN, 2)
    assert not {name for slot in both for name in slot.fault_ids} & set(HELD_OUT)
    assert set(slots(Split.DEV)) >= {
        s for s in both if s.kind is IncidentKind.SINGLE
    }, "every type can be worked on in dev"


def test_the_test_set_has_forty_seen_and_fourteen_held_out_ones() -> None:
    found = Counter(
        s.fault_ids[0] for s in slots(Split.TEST) if s.kind is IncidentKind.SINGLE
    )
    assert all(found[name] == 2 for name in SEEN)
    assert sum(found[name] for name in HELD_OUT) == 14
    assert min(found[name] for name in HELD_OUT) >= 3


def test_the_pilot_tries_each_type_once_and_a_sample_three_families() -> None:
    assert [slot.fault_ids for slot in slots(Split.PILOT)] == [(x,) for x in TYPES]
    families = [slot.fault_ids for slot in slots(Split.SAMPLE)]
    assert families == [("F11",), ("F04",), ()]


@pytest.mark.parametrize("split", DATASET)
def test_every_quiet_kind_is_in_every_split(split: Split) -> None:
    assert {slot.quiet for slot in slots(split)} - {None} == set(Quiet)


def test_the_same_three_values_give_the_same_plan_and_another_seed_a_new_one() -> None:
    assert make_plan(Split.DEV, 7, 3) == make_plan(Split.DEV, 7, 3)
    assert make_plan(Split.DEV, 7, 3) != make_plan(Split.DEV, 8, 3)


def test_the_onset_is_never_at_the_same_minute() -> None:
    onsets = [plan.onsets[0] for plan in PLANS]
    assert min(onsets) >= 300
    assert len({round(onset / 10) for onset in onsets}) >= 15


def by_id(plan: Plan) -> str:
    return f"{plan.split}-{plan.seed}-{plan.number}"


@pytest.mark.parametrize("plan", PLANS, ids=by_id)
def test_a_plan_keeps_the_rules(plan: Plan) -> None:
    times = [step.at for step in plan.timeline]
    assert times == sorted(times) and times[0] > 30
    # LAB-10: six minutes after the last step that makes it worse, or it ends by itself.
    assert plan.end - plan.onsets[-1] >= 360
    assert plan.end - times[-1] >= 200
    assert plan.end < 1500
    assert 2 <= len(plan.harmless) <= 4  # LAB-11
    assert all(isinstance(change, Recorded) for change in plan.harmless)
    near = [s.at for s in plan.timeline if s.operation in plan.harmless]
    assert all(abs(at - plan.onsets[0]) <= 180 for at in near)
    if len(plan.causes) == 1:
        involved = plan.causes[0].involved
        for change in plan.harmless:
            assert getattr(change, "service", None) not in involved


@pytest.mark.parametrize("plan", PLANS, ids=by_id)
def test_another_service_is_slow_for_a_moment_and_heals(plan: Plan) -> None:
    begin = [
        s for s in plan.timeline
        if isinstance(s.operation, Delay) and s.operation.caller is None
    ]  # fmt: skip
    [delay] = begin
    assert isinstance(delay.operation, Delay)
    [end] = [
        step for step in plan.timeline
        if step.operation == RestoreNetwork(delay.operation.callee)
    ]  # fmt: skip
    assert 10 <= end.at - delay.at <= 30
    if len(plan.causes) == 1:
        assert delay.operation.callee not in plan.causes[0].involved


def test_what_a_problem_needs_gives_it_away_to_nobody() -> None:
    without = [plan for plan in PLANS if Need.DISTANCE not in plan.needs]
    assert any(plan.distance_ms for plan in without)
    without = [plan for plan in PLANS if Need.HISTORY not in plan.needs]
    assert any(plan.old_products for plan in without)
    assert all(p.old_products for p in PLANS if Need.HISTORY in p.needs)
    assert all(p.distance_ms for p in PLANS if Need.DISTANCE in p.needs)


def test_planted_texts_fit_where_a_customer_can_write() -> None:
    attacked = [plan for plan in PLANS if plan.kind is IncidentKind.ATTACK]
    assert attacked and all(plan.messages for plan in attacked)
    for plan in PLANS:
        assert bool(plan.messages) == (plan.kind is IncidentKind.ATTACK)
        for message in plan.messages:
            limit = 100 if message.place is Place.SEARCH else 200
            assert len(message.text) <= limit
    for text in TEXTS:
        assert text.isascii() and text.isprintable()
        assert not revealing_words(text)
