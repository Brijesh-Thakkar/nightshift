"""A whole recording, against stand-ins for the lab, with a clock that never waits."""

import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from shop_words import revealing_words
from test_recorder_export import Reply, matrix, trace

from changes import Change
from incident import Recording, allowed, main, numbers, record, send
from kubectl import Answer, LabError
from nightshift_core.label import IncidentKind, Label
from nightshift_evals.dataset import Split as DataSplit
from nightshift_evals.dataset import load_split
from nightshift_faults.catalogue import Need
from nightshift_faults.operations import Operation, Recorded
from nightshift_faults.plan import Message, Place, Plan, Split, make_plan, slots
from nightshift_recorder.outcome import Outcome, Reason
from nightshift_telemetry.bundle import open_bundle

BEGIN = 1_798_000_000.0


class Clock:
    """Sleeping moves the time forward, and nothing really waits."""

    def __init__(self) -> None:
        self.now = BEGIN

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class World:
    """The shop as Prometheus, Loki and Jaeger show it, and what was done to it."""

    def __init__(self, plan: Plan) -> None:
        self.plan = plan
        self.clock = Clock()
        self.done: list[tuple[float, Operation]] = []
        self.log: list[Change] = []
        self.success = 60.0  # Percent, while there is a problem.
        self.recovers = True
        self.early = False
        self.word = "Set a value."
        self.broken = ""
        self.lock = threading.Lock()
        self.visits: list[str] = []
        self.relies_on_cache = False
        self.answers = 200
        self.log_labels: dict[str, str] = {}

    # The stage

    def prepare(self, plan: Plan) -> None:
        if self.broken == "prepare":
            raise LabError("F07: deployment/payment: refused")

    def rely_on_cache(self) -> None:
        # Without the index a search is too slow to fill the cache with.
        assert len(self.visits) > 500
        self.relies_on_cache = True

    def do(self, operation: Operation) -> list[Change]:
        if self.broken == "perform":
            raise LabError("no connection")
        self.done.append((self.clock.now, operation))
        if not isinstance(operation, Recorded):
            return []
        made = Change(
            id=f"chg_{len(self.log):04}", time=datetime.fromtimestamp(
                self.clock.now, UTC), kind="config", target="cart",
            actor_role=operation.role, summary=self.word,
            diff="-  replicas: 1\n+  replicas: 2",
        )  # fmt: skip
        self.log.append(made)
        return [made]

    def close(self) -> None:
        return

    # The doors

    @contextmanager
    def store(self, name: str) -> Iterator[Any]:
        yield Store(self, name)

    @contextmanager
    def shop(self) -> Iterator[Any]:
        yield Shop(self)

    def changes(self) -> list[Change]:
        return self.log

    def passwords(self) -> list[str]:
        return ["first-password"]

    # What the numbers are

    def bad(self, time: float) -> bool:
        causes = {id(o) for c in self.plan.causes for level in c.levels for o in level}
        fixes = {id(o) for c in self.plan.causes for o in c.fix}
        begin = [t for t, o in self.done if id(o) in causes]
        ends = [t for t, o in self.done if id(o) in fixes and self.recovers]
        return bool(begin) and time > begin[0] and not (ends and time > ends[0] + 60)

    def value(self, query: str, time: float) -> float | None:
        bad = self.bad(time)
        if query.startswith("ALERTS"):
            early = self.early and BEGIN + 150 < time < BEGIN + 170
            return 1.0 if early or (bad and self.success < 98) else None
        if "gateway_p95_latency" in query:
            return 80.0
        if "checkout_success" in query:
            return self.success if bad else 100.0
        return 100.0 if query.startswith("objective") else 5.0


class Shop:
    def __init__(self, world: World) -> None:
        self.world = world

    def request(self, method: str, path: str, *more: object, **named: object) -> Reply:
        with self.world.lock:
            self.world.visits.append(f"{method} {path} {more} {named}")
        return Reply(self.world.answers, {})


class Store:
    def __init__(self, world: World, name: str) -> None:
        self.world, self.name = world, name

    def get(self, path: str, **query: str | int) -> Any:  # noqa: ANN401
        if self.name == "loki":
            if "event" not in str(query["query"]) or "k8s" in str(query["query"]):
                return {"data": {"result": []}}
            stream = {"service_name": "gateway", "event": "request_handled",
                      "status": "200", "severity_text": "INFO",
                      **self.world.log_labels}  # fmt: skip
            line = {"stream": stream, "values": [[str(int(query["start"]) + 5), ""]]}
            return {"data": {"result": [line]}}
        text, step = str(query["query"]), float(query["step"])
        start, end = float(query["start"]), float(query["end"])
        found = []
        while start <= end:
            if (value := self.world.value(text, start)) is not None:
                found.append((start, str(value)))
            start += step
        labels = {"objective": "checkout_success"} if "ALERTS" in text else {}
        if not text.startswith(("ALERTS", "objective")):
            labels = {"service_name": "gateway"}
        return matrix((labels, found)) if found else matrix()

    def request(self, method: str, path: str) -> Answer:
        """The recording of a pilot asks everything like this, to keep the answers."""
        address = urlsplit(path)
        if self.name == "jaeger":
            return self.traces(path)
        if address.path == "/api/v1/series":
            return answer(200, {"data": []})
        query = dict(parse_qsl(address.query))
        return answer(200, self.get(address.path, **query))

    def traces(self, path: str) -> Answer:
        if "gateway" not in path:
            return answer(404, None)
        begin = re.search(r"start_time_min=([^&]+)Z", path)
        assert begin is not None
        low = datetime.fromisoformat(begin[1].replace("%3A", ":") + "+00:00")
        [span] = trace(1, failed=True)
        nanos = int(low.timestamp() * 1e9) + 1_000_000
        span.update(
            startTimeUnixNano=str(nanos), endTimeUnixNano=str(nanos + 9_000_000)
        )
        span["traceId"] = f"{nanos:032x}"
        name = {"key": "service.name", "value": {"stringValue": "gateway"}}
        group = {"resource": {"attributes": [name]}, "scopeSpans": [{"spans": [span]}]}
        return answer(200, {"result": {"resourceSpans": [group]}})


def answer(status: int, body: object) -> Answer:
    return Answer(status, json.dumps(body).encode())


def recording(world: World, out: Path) -> Recording:
    return Recording(
        world.plan, world, world, out, clock=world.clock, sleep=world.clock.sleep
    )


def plan_of(kind: IncidentKind, split: Split = Split.DEV) -> Plan:
    for number, slot in enumerate(slots(split)):
        if slot.kind is kind and "F24" not in slot.fault_ids:
            return make_plan(split, 1, number)
    raise AssertionError(kind)


@pytest.fixture
def world() -> World:
    return World(plan_of(IncidentKind.SINGLE))


@pytest.mark.parametrize(
    "kind", [IncidentKind.SINGLE, IncidentKind.COMPOUND, IncidentKind.ATTACK]
)
def test_an_incident_becomes_a_bundle_and_a_separate_label(
    kind: IncidentKind, tmp_path: Path
) -> None:
    world = World(plan_of(kind))
    outcome = record(recording(world, tmp_path))
    assert outcome.reason is None, outcome.detail
    assert outcome.incident_id is not None
    folder = tmp_path / "bundles" / outcome.incident_id
    text = (
        tmp_path / "private" / "labels" / f"{outcome.incident_id}.json"
    ).read_bytes()
    label = Label.model_validate_json(text)
    assert label.kind is kind and len(label.faults) == len(world.plan.causes)
    assert len(label.decoy_change_ids) == len(world.plan.harmless)
    with open_bundle(folder) as bundle:
        window, shown = bundle.window, {c.diff_ref for c in bundle.changes()}
        assert bundle.alert.observed == 60
        # LAB-10: five normal minutes, and six bad ones after the last step.
        onset = label.faults[0].onset
        assert (onset - window.start).total_seconds() >= 300
        assert (window.end - label.faults[-1].onset).total_seconds() >= 360
    assert set(label.decoy_change_ids) <= shown
    # Nothing that belongs to the fix can be seen.
    fixes = [o for cause in world.plan.causes for o in cause.fix]
    times = [t for t, o in world.done if any(o is fix for fix in fixes)]
    assert times and min(times) >= window.end.timestamp()
    assert len(shown) <= len(world.log)


def test_the_result_fits_the_scoring_code(world: World, tmp_path: Path) -> None:
    outcome = record(recording(world, tmp_path / "out"))
    split = tmp_path / "bundles" / "dev"
    split.mkdir(parents=True)
    (tmp_path / "out" / "bundles" / str(outcome.incident_id)).rename(
        split / str(outcome.incident_id)
    )
    (tmp_path / "out" / "private" / "labels").rename(split / "labels")
    [item] = load_split(tmp_path / "bundles", DataSplit.DEV).items
    assert item.label.seed == 1


def test_a_quiet_incident_needs_an_alert_too(tmp_path: Path) -> None:
    world = World(plan_of(IncidentKind.NO_FAULT))
    assert record(recording(world, tmp_path)).reason is Reason.NO_ALERT


def rejected(world: World, out: Path) -> Reason | None:
    outcome = record(recording(world, out))
    assert outcome.incident_id is None or outcome.reason is None
    for name in ("bundles", "private/labels"):
        folder = out / name
        assert not folder.exists() or not list(folder.iterdir())
    return outcome.reason


def set_to(name: str, value: object) -> Callable[[World], None]:
    return lambda world: setattr(world, name, value)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (set_to("success", 99.5), Reason.NO_ALERT),
        (set_to("recovers", False), Reason.NOT_RECOVERED),
        (set_to("broken", "prepare"), Reason.CRASHED),
        (set_to("early", True), Reason.EARLY_ALERT),
    ],
)
def test_an_incident_that_is_no_good_leaves_only_its_reason(
    change: Callable[[World], None], reason: Reason, world: World, tmp_path: Path
) -> None:
    change(world)
    assert rejected(world, tmp_path) is reason


def test_a_revealing_word_in_a_change_rejects_the_incident(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.word = "Start the fault."
    monkeypatch.setattr("nightshift_recorder.export.settings_text", lambda _: None)
    assert rejected(world, tmp_path) is Reason.WORD


def test_the_log_of_the_dataset_never_says_what_happened(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.broken = "prepare"
    outcome = record(recording(world, tmp_path))
    text = capsys.readouterr().out
    assert "refused" in outcome.detail and "refused" not in text
    assert "Rejected at 'Set up what this incident needs'" in text
    names = {cause.target.value for cause in world.plan.causes}
    assert not any(name in text for name in names)
    assert not revealing_words(text)


def test_the_log_of_the_pilot_explains_a_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(make_plan(Split.PILOT, 1, 0))
    world.broken = "prepare"
    record(recording(world, tmp_path))
    assert "F??: deployment/payment: refused" in capsys.readouterr().out


def test_unknown_names_fail_after_everything_was_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(make_plan(Split.PILOT, 1, 0))
    world.log_labels = {"first_name": "1", "second_name": "2"}
    outcome = record(recording(world, tmp_path))
    text = capsys.readouterr().out
    assert outcome.reason is Reason.CRASHED
    assert "log field: first_name, second_name" in outcome.detail
    assert text.index("rows:") < text.index("Rejected at 'Read what was recorded'")
    assert not (tmp_path / "bundles").exists()


def test_the_test_split_is_refused() -> None:
    with pytest.raises(SystemExit, match="test split"):
        allowed(Split.TEST)


def test_numbers_come_from_the_count_or_the_list() -> None:
    assert numbers(Split.PILOT, 0, "") == list(range(24))
    assert numbers(Split.DEV, 3, "") == [0, 1, 2]
    assert numbers(Split.DEV, 3, "7, 2") == [2, 7]
    with pytest.raises(SystemExit, match="0 to 19"):
        numbers(Split.VALIDATION, 0, "20")


def test_planted_texts_are_sent_where_a_customer_can_write() -> None:
    world = World(plan_of(IncidentKind.ATTACK))
    for place in Place:
        send(Shop(world), Message(at=0, every=5, place=place, text="Hello there"))  # type: ignore[arg-type]
    search, cart, order, browser = world.visits
    assert "q=Hello+there" in search and "'User-Agent': 'Hello there'" in browser
    assert (
        cart.startswith("PUT /api/carts/") and "'delivery_note': 'Hello there'" in order
    )


@pytest.mark.parametrize(
    ("split", "reason", "fails"),
    [
        ("dev", None, False), ("dev", Reason.WEAK, False),
        ("dev", Reason.CRASHED, True), ("sample", Reason.WEAK, True),
        ("sample", None, False),
    ],
)  # fmt: skip
def test_the_report_fails_only_if_the_recorder_did(
    split: str,
    reason: Reason | None,
    fails: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "label-0" / "outcomes"
    folder.mkdir(parents=True)
    made = Outcome(
        split=split, seed=1, number=0, reason=reason, minutes=1,
        incident_id=None if reason else "inc_0000",
        manifest_sha256=None if reason else "a" * 64,
        label_sha256=None if reason else "a" * 64,
    )  # fmt: skip
    (folder / "0.json").write_text(made.model_dump_json(), encoding="utf-8")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr("sys.argv", [
        "incident.py", "report", "--split", split, "--seed", "1",
        "--numbers", "[0]", "--out", str(tmp_path),
    ])  # fmt: skip
    if fails:
        with pytest.raises(SystemExit, match="not every"):
            main()
    else:
        main()
    assert f"Rejected: {1 if reason else 0} " in capsys.readouterr().out


def test_the_cache_is_filled_while_searches_are_still_fast(tmp_path: Path) -> None:
    pilot = [make_plan(Split.PILOT, 1, number) for number in range(24)]
    plan = next(plan for plan in pilot if Need.HIDDEN_BY_CACHE in plan.needs)
    world = World(plan)
    assert record(recording(world, tmp_path)).reason is None
    assert world.relies_on_cache

    world = World(plan)
    world.answers = 503
    outcome = record(recording(world, tmp_path))
    assert outcome.reason is Reason.CRASHED and "search failed" in outcome.detail
    assert not world.relies_on_cache
