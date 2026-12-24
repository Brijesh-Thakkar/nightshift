"""Writing, checking and counting incidents."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import bundle_builder
import pytest
from bundle_builder import ALERT_SECOND, END_SECOND, example
from shop_words import revealing_words
from test_recorder_export import Store, matrix

from nightshift_core.alert import Alert, Objective
from nightshift_core.components import ComponentId
from nightshift_core.label import Impact
from nightshift_core.manifest import BundleFile
from nightshift_evals.baselines import BASELINES
from nightshift_recorder import writer
from nightshift_recorder.checks import Problem, check_bundle, texts
from nightshift_recorder.export import RecordError, Tables
from nightshift_recorder.impact import (
    Target,
    drop,
    fired_alerts,
    growth,
    held,
    is_enough,
    is_well,
    make_alert,
)
from nightshift_recorder.outcome import Outcome, Reason, report
from nightshift_recorder.writer import Span, new_incident_id, write_bundle
from nightshift_telemetry.bundle import Bundle, open_bundle

START = bundle_builder.START.timestamp()
SPAN = Span(START, START + END_SECOND)
LATER = bundle_builder.at(END_SECOND + 5).isoformat()


def alert(incident_id: str = "inc_0001") -> Alert:
    return Alert(
        schema_version="1.0",
        incident_id=incident_id,
        objective=Objective.CHECKOUT_SUCCESS,
        service=ComponentId.GATEWAY,
        fired_at=bundle_builder.at(ALERT_SECOND),
        observed=91.5,
        target=99,
        summary="Checkout success is below its objective.",
    )


def tables() -> Tables:
    """The example of the other tests, with names as the recorder writes them."""
    built = example()
    found = Tables()
    for table in ("metrics", "k8s", "recovery", "changes", "traces", "logs"):
        columns = [part.split()[0].strip('"') for part in
                   bundle_builder.COLUMNS[table].replace("MAP(VARCHAR, VARCHAR)", "MAP")
                   .split(", ")]  # fmt: skip
        rows = [
            {
                key: value.isoformat() if isinstance(value, datetime) else value
                for key, value in zip(columns, row, strict=True)
            }
            for row in getattr(built, table)
        ]
        setattr(found, table, rows)
    for row in found.logs:
        row.update(template_id="request_handled", fields={"status": "200"})
        row["trace_id"] = None
    for number, row in enumerate(found.traces):
        row.update(trace_id=f"{number:032x}", span_id=f"{number:016x}")
    for row in found.changes:
        row["summary"] = "version: 0.1.0 -> 0.3.1"
    return found


def check(folder: Path, **more: object) -> list[Problem]:
    options: dict[str, object] = {
        "words": revealing_words,
        "passwords": ["first-password"],
        "hidden_changes": ["chg_fix"],
        "must_run": list(BASELINES.values()),
        **more,
    }
    return check_bundle(folder, **options)  # type: ignore[arg-type]


def test_a_written_bundle_opens_and_passes_every_check(tmp_path: Path) -> None:
    folder = write_bundle(tmp_path, alert(), SPAN, tables())
    assert {path.name for path in folder.iterdir()} == {"manifest.json", *BundleFile}
    with open_bundle(folder) as bundle:
        assert bundle.alert == alert()
        assert len(bundle.changes()) == 1 and bundle.metric_series()
    assert check(folder) == []


def test_ids_are_random_and_valid() -> None:
    ids = {new_incident_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(alert(name).incident_id == name for name in ids)


def test_a_bundle_that_is_too_large_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(writer, "MAX_BUNDLE_BYTES", 1000)
    with pytest.raises(RecordError, match="too much"):
        write_bundle(tmp_path, alert(), SPAN, tables())


def broken(edit: Callable[[Tables], None], folder: Path) -> list[Problem]:
    found = tables()
    edit(found)
    return check(write_bundle(folder, alert(), SPAN, found))


def reasons(problems: list[Problem]) -> set[Reason]:
    return {reason for reason, _ in problems}


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (lambda t: t.changes[0].update(summary="Inject a delay"), Reason.WORD),
        (lambda t: t.recovery[0].update(labels={"route": "chaos"}), Reason.WORD),
        (lambda t: t.logs[0].update(fields={"reason": "F07"}), Reason.WORD),
        (lambda t: t.changes[0].update(summary="a first-password b"), Reason.SECRET),
        (lambda t: t.logs[0].update(fields={"user_agent": "AKIA" + "A1B2" * 4}),
         Reason.SECRET),
        (lambda t: t.changes[0].update(diff_ref="chg_fix"), Reason.FIX_VISIBLE),
        (lambda t: t.metrics[0].update(metric="surprise"), Reason.UNKNOWN_NAME),
        (lambda t: t.k8s[0].update(reason="Odd"), Reason.UNKNOWN_NAME),
        (lambda t: t.k8s[0].update(service="k6"), Reason.INVALID),
        (lambda t: t.changes[0].update(ts=LATER), Reason.INVALID),
        (lambda t: t.traces.clear(), Reason.TOOL),
    ],
)  # fmt: skip
def test_what_must_not_be_in_a_bundle_is_found(
    edit: Callable[[Tables], None], reason: Reason, tmp_path: Path
) -> None:
    assert reason in reasons(broken(edit, tmp_path))


def test_the_report_has_every_name_and_repeats_no_line(tmp_path: Path) -> None:
    def edit(found: Tables) -> None:
        for number, row in enumerate(found.metrics[:5]):
            row["metric"] = f"surprise_{number}"
        for number, row in enumerate(found.metrics[5:9]):
            row["labels"] = {"route": f"chaos {number}"}

    problems = broken(edit, tmp_path)
    names = ", ".join(f"surprise_{number}" for number in range(5))
    assert (Reason.UNKNOWN_NAME, f"metric: {names}") in problems
    assert len(problems) == len(set(problems))


@pytest.mark.parametrize("name", ["label.json", "labels", "inc_0001.json"])
def test_a_label_inside_a_bundle_is_found(name: str, tmp_path: Path) -> None:
    folder = write_bundle(tmp_path, alert(), SPAN, tables())
    (folder / name).write_text("{}", encoding="utf-8")
    assert reasons(check(folder)) == {Reason.INVALID}


def test_every_column_with_text_is_searched(tmp_path: Path) -> None:
    folder = write_bundle(tmp_path, alert(), SPAN, tables())
    places = {place for place, _ in texts(folder)}
    assert {"a file name", "alert.json", "manifest.json"} <= places
    assert {
        "logs.parquet, fields", "changes.parquet, summary", "k8s.parquet, pod",
        "traces.parquet, operation", "recovery.parquet, metric",
    } <= places  # fmt: skip


def test_a_crash_of_a_baseline_counts_but_its_answer_does_not(tmp_path: Path) -> None:
    folder = write_bundle(tmp_path, alert(), SPAN, tables())

    def crash(_: Bundle) -> object:
        raise ZeroDivisionError

    assert reasons(check(folder, must_run=[crash])) == {Reason.BASELINE}
    assert check(folder, must_run=[lambda _: "a wrong answer"]) == []


# The impact gate


def every(*values: float, step: float = 10) -> list[tuple[float, float]]:
    return [(START + step * n, value) for n, value in enumerate(values)]


def test_a_minute_is_needed() -> None:
    assert held(every(*[0.0] * 5, *[8.0] * 6, *[0.0] * 5)) == 0
    assert held(every(*[0.0] * 5, *[8.0] * 7, *[0.0] * 5)) == 8
    assert held(every(3, 9, 9, 9, 4, 9, 9, 9)) == 4
    assert held(every(9, 9, 9)) == 0


def test_a_gap_starts_the_minute_again() -> None:
    samples = every(*[8.0] * 9)
    assert held([*samples[:4], *samples[6:]]) == 0


def test_impact_is_measured_against_the_normal_median() -> None:
    normal = every(100, 99, 100, 100)
    assert drop(normal, every(*[90.0] * 8)) == 10
    assert growth(every(80, 100, 90), every(*[450.0] * 8)) == 5
    with pytest.raises(RecordError, match="normal"):
        drop([], normal)


@pytest.mark.parametrize(
    ("numbers", "enough"),
    [((1.9, 1.9, 1.9), False), ((2, 1, 0), True), ((0, 2, 0), True), ((0, 1, 2), True)],
)
def test_one_of_three_numbers_is_enough(
    numbers: tuple[float, float, float], enough: bool
) -> None:
    impact = Impact(
        success_drop_points=numbers[0],
        p95_ratio=numbers[1],
        notification_drop_points=numbers[2],
    )
    assert is_enough(impact) == enough


GOOD = {"checkout": [100.0] * 7, "order": [100.0] * 7, "gateway": [80.0] * 7}


@pytest.mark.parametrize(
    ("last", "well"),
    [
        ({}, True),
        ({"checkout": [97.0, *[100.0] * 6]}, False),
        ({"checkout": [100.0] * 3}, False),
        # A sample can miss an order that the next one has.
        ({"order": [100.0, 96.0, 100.0, 100.0, 91.0, 100.0, 97.5]}, True),
        ({"order": [100.0, 96.0, 97.0, 100.0, 91.0, 100.0, 97.5]}, False),
        ({"gateway": [80.0, 170.0, 90.0, 85.0, 200.0, 90.0, 80.0]}, True),
        ({"gateway": [240.0] * 7}, True),
        ({"gateway": [260.0] * 7}, False),
    ],
)
def test_the_shop_is_well_after_a_whole_good_minute(
    last: dict[str, list[float]], well: bool
) -> None:
    def answer(_: str, query: dict[str, str]) -> object:
        name = next(name for name in GOOD if f'"{name}' in query["query"])
        after = float(query["start"]) > START + 300
        values = {**GOOD, **last}[name] if after else GOOD[name]
        return matrix(({}, [(t, str(v)) for t, v in every(*values)]))

    assert is_well(Store(answer), START, START + 300, START + 900) == well


def test_the_alert_is_the_first_one_that_really_fired() -> None:
    def answer(_: str, query: dict[str, str]) -> object:
        if query["query"].startswith("ALERTS"):
            return matrix(
                ({"objective": "checkout_success"}, [(START + 90, "1")]),
                ({"objective": "order_notification"}, [(START + 40, "1")]),
                ({"objective": "order_notification"}, [(START + 70, "1")]),
            )
        assert "order_notification" in query["query"]
        return matrix(({}, [(START + 30, "98.0"), (START + 40, "71.234")]))

    store = Store(answer)
    found = fired_alerts(store, START, START + 100)
    assert [f.objective for f in found] == [
        Objective.ORDER_NOTIFICATION, Objective.CHECKOUT_SUCCESS,
    ]  # fmt: skip
    targets = {
        Objective.ORDER_NOTIFICATION: Target(ComponentId.NOTIFIER, 99, "Too late.")
    }
    made = make_alert(store, "inc_0001", found[0], targets)
    assert made.service is ComponentId.NOTIFIER and made.observed == 71.23
    assert made.fired_at == datetime.fromtimestamp(START + 40, UTC)


# Outcomes


def outcome(number: int, reason: Reason | None = None) -> Outcome:
    return Outcome(
        split="dev", seed=1, number=number, reason=reason, minutes=20,
        incident_id=None if reason else f"inc_{number:04}",
        manifest_sha256=None if reason else "a" * 64,
        label_sha256=None if reason else "b" * 64,
    )  # fmt: skip


def test_a_rejected_or_lost_incident_is_always_counted() -> None:
    found = report([1, 2, 3, 4, 5], [
        outcome(1), outcome(2, Reason.WEAK), outcome(4), outcome(5, Reason.WEAK),
    ])  # fmt: skip
    assert (found.planned, found.accepted, found.rejected) == (5, 2, 3)
    assert found.rejection_rate == 0.6
    assert found.reasons == {Reason.WEAK: 2, Reason.LOST: 1}
    assert found.again == (2, 3, 5)
    assert "Rejected: 3 (60%)" in found.table()


def test_outcomes_that_do_not_fit_are_refused() -> None:
    with pytest.raises(ValueError, match="nobody asked"):
        report([1], [outcome(2)])
    with pytest.raises(ValueError, match="two outcomes"):
        report([1], [outcome(1), outcome(1)])
    with pytest.raises(ValueError, match="has an ID"):
        Outcome(**{**outcome(1).model_dump(), "incident_id": None})
    with pytest.raises(ValueError, match="has hashes"):
        Outcome(**{**outcome(1).model_dump(), "label_sha256": None})


def test_the_summary_says_nothing_about_an_incident() -> None:
    text = report([1, 2], [outcome(1), outcome(2, Reason.WEAK)]).table()
    assert not revealing_words(text) and "inc_" not in text
    assert not any(revealing_words(reason.value) for reason in Reason)
