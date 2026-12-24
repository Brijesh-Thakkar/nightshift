"""Records incidents on a running lab (LAB-10 to LAB-15).

    python lab/faults/incident.py plan --split dev --seed 1 --count 40
    python lab/faults/incident.py record --split dev --seed 1 --number 0 --out DIR
    python lab/faults/incident.py report --numbers "[0, 1]" --out DIR

The log never says what an incident is about. For the dataset it names only the step
that failed. The rest is in DIR/private, together with the labels.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode
from uuid import uuid4

from shop_words import revealing_words

import objectives
from changes import SHOP, Change, ChangeLog, Role
from cluster import Lab, plain_output
from kubectl import MANIFESTS, Answer, HttpClient, LabError
from nightshift_core.alert import Alert, Objective
from nightshift_core.components import ComponentId
from nightshift_core.label import Impact, InjectedFault, Label
from nightshift_evals.baselines import BASELINES
from nightshift_faults.catalogue import Need
from nightshift_faults.operations import Operation
from nightshift_faults.plan import Message, Place, Plan, Split, make_plan, slots
from nightshift_recorder import impact
from nightshift_recorder.checks import check_bundle
from nightshift_recorder.export import (
    PodNames,
    RecordError,
    Tables,
    TraceReader,
    check_names,
    missing_metrics,
    read_changes,
    read_events,
    read_logs,
    read_metrics,
    read_states,
)
from nightshift_recorder.outcome import Outcome, Reason, report
from nightshift_recorder.writer import Span, new_incident_id, write_bundle
from stage import Stage

MIN_DEGRADED_S = 360
READY_LIMIT_S = 480
RECOVERY_LIMIT_S = 600
QUIET_AFTER_S = 90
# Telemetry needs some seconds from a service to where it is stored.
LAG_S = 20
TRACE_PAUSE_S = 30
WARM_THREADS = 3
WARM_ATTEMPTS = 5
STORES = {"prometheus": 9090, "loki": 3100, "jaeger": 16686}
# Labels, outcomes and details. Never uploaded together with the bundles.
PRIVATE = "private"
# These two aren't part of the dataset, so their log may explain a failure.
OPEN = (Split.PILOT, Split.SAMPLE)
FAULT_ID = re.compile(r"\bF\d\d\b")


class Rejected(Exception):  # noqa: N818  (it isn't an error)
    def __init__(self, reason: Reason, detail: str = "") -> None:
        super().__init__(reason.value)
        self.reason, self.detail = reason, detail


class Performer(Protocol):
    """The part of the stage that a recording needs."""

    def prepare(self, plan: Plan) -> None: ...
    def rely_on_cache(self) -> None: ...
    def do(self, operation: Operation) -> list[Change]: ...
    def close(self) -> None: ...


class Doors(Protocol):
    """Ways into the lab: the three stores, the shop, its change log and passwords."""

    def store(self, name: str) -> AbstractContextManager[HttpClient]: ...
    def shop(self) -> AbstractContextManager[HttpClient]: ...
    def changes(self) -> list[Change]: ...
    def passwords(self) -> list[str]: ...


@dataclass
class ClusterDoors:
    lab: Lab

    def store(self, name: str) -> AbstractContextManager[HttpClient]:
        return self.lab.kubectl.forward("telemetry", name, STORES[name])

    def shop(self) -> AbstractContextManager[HttpClient]:
        return self.lab.kubectl.forward(SHOP, "gateway", 8080)

    def changes(self) -> list[Change]:
        return ChangeLog(self.lab.kubectl, Role.OPERATOR).read()

    def passwords(self) -> list[str]:
        found = self.lab.kubectl.find("secret", "postgres-passwords", SHOP)
        data = found["data"] if found else {}
        return [base64.b64decode(value).decode() for value in data.values()]


@dataclass
class Recording:
    plan: Plan
    stage: Performer
    doors: Doors
    out: Path
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    step: str = ""
    begin: float = 0.0
    onsets: list[float] = field(default_factory=list)
    harmless: list[Change] = field(default_factory=list)
    last_change: float = 0.0
    problems: list[BaseException] = field(default_factory=list)

    def say(self, step: str) -> None:
        self.step = step
        stamp = datetime.fromtimestamp(self.clock(), UTC).strftime("%H:%M:%S")
        print(f"{stamp} {step} ...", flush=True)

    def run(self) -> str:
        """Record the incident, and return its ID. Raises Rejected if it is no good."""
        plan = self.plan
        self.say("Set up what this incident needs")
        self.stage.prepare(plan)
        if Need.HIDDEN_BY_CACHE in plan.needs:
            self.warm_cache()
            if self.problems:
                raise self.problems[0]
            self.stage.rely_on_cache()
        self.say("Wait until everything is normal")
        self.wait_until_normal()

        self.begin = self.clock()
        done = threading.Event()
        jaeger = TraceReader(Reopened(self.doors, "jaeger"))
        helpers = [threading.Thread(target=self.collect, args=(jaeger, done))]
        helpers += [
            threading.Thread(target=self.write_as_customer, args=(message, done))
            for message in plan.messages
        ]
        self.say("Record")
        for helper in helpers:
            helper.start()
        try:
            self.perform()
            end = self.wait_for_the_end()
        finally:
            done.set()
        for helper in helpers:
            helper.join(timeout=120)
            if helper.is_alive():
                raise LabError("a helper still runs, two minutes after the end")
        if self.problems:
            raise self.problems[0]

        self.say("Take the problem away, and wait for the shop to recover")
        span = Span(self.begin, end)
        self.sleep(1)  # So nothing of the fix can carry the window's last moment.
        fix = self.fix()
        recovered = self.wait_for_recovery(span)

        self.say("Read what was recorded")
        jaeger.read(max(self.begin, end - TRACE_PAUSE_S - LAG_S), end)
        with self.doors.store("prometheus") as prometheus:
            alert = self.alert(prometheus, span)
            measured = impact.measure(prometheus, span.start, self.onsets[0], end)
        if plan.causes and not impact.is_enough(measured):
            raise Rejected(Reason.WEAK, measured.model_dump_json())
        if not recovered:
            raise Rejected(Reason.NOT_RECOVERED, measured.model_dump_json())
        tables = self.read_tables(span, jaeger)
        label = self.label(alert.incident_id, measured if plan.causes else None)

        self.say("Write and check the bundle")
        try:
            folder = write_bundle(self.out / "bundles", alert, span, tables)
        except RecordError as error:
            raise Rejected(Reason.TOO_LARGE, str(error)) from error
        self.check(folder, [change.id for change in fix])
        labels = self.out / PRIVATE / "labels"
        labels.mkdir(parents=True, exist_ok=True)
        path = labels / f"{alert.incident_id}.json"
        path.write_text(label.model_dump_json(indent=2), encoding="utf-8")
        return alert.incident_id

    # Before

    def warm_cache(self) -> None:
        """Search for everything once, as customers did for days."""
        folder = MANIFESTS / "traffic"
        items = json.loads((folder / "catalogue.json").read_text(encoding="utf-8"))
        names = [item["name"] for item in items]
        traffic = json.loads((folder / "traffic.json").read_text())
        searches = [
            *names, *traffic["other_searches"],
            *(f"{style} {name}" for name in names for style in traffic["styles"]),
        ]  # fmt: skip

        def work(mine: Sequence[str]) -> None:
            with self.doors.shop() as shop:
                for text in mine:
                    path = f"/api/products?{_query(text)}"
                    # A search that failed isn't in the cache, and would be slow later.
                    if not any(
                        shop.request("GET", path).status == 200
                        for _ in range(WARM_ATTEMPTS)
                    ):
                        raise LabError("a search failed again and again")

        threads = [
            threading.Thread(
                target=self.guarded, args=(work, searches[n::WARM_THREADS])
            )
            for n in range(WARM_THREADS)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def guarded[T](self, work: Callable[[T], object], argument: T) -> None:
        """Keep the error of a thread, so that it isn't lost."""
        try:
            work(argument)
        except Exception as error:  # noqa: BLE001  (raised again by the main thread)
            self.problems.append(error)

    def wait_until_normal(self) -> None:
        """Wait for a whole minute without any alert and with a value for everything."""
        limit = self.clock() + READY_LIMIT_S
        good_since: float | None = None
        while self.clock() < limit:
            with self.doors.store("prometheus") as prometheus:
                now = self.clock()
                quiet = not impact.fired_alerts(prometheus, now - 10, now)
                known = all(
                    impact.objective(prometheus, name, now - 15, now)
                    for name in Objective
                )
            if quiet and known:
                good_since = good_since or now
                if now - good_since >= 60:
                    return
            else:
                good_since = None
            self.sleep(5)
        raise LabError(f"the shop wasn't normal within {READY_LIMIT_S} s")

    # During

    def perform(self) -> None:
        for step in self.plan.timeline:
            self.sleep(max(0.0, self.begin + step.at - self.clock()))
            now = self.clock()
            if step.at in self.plan.onsets[len(self.onsets) :]:
                self.onsets.append(now)
            made = self.stage.do(step.operation)
            if step.operation in self.plan.harmless:
                self.harmless += made
            elif step.at >= self.plan.onsets[0]:
                self.last_change = self.clock()

    def wait_for_the_end(self) -> float:
        end = max(self.begin + self.plan.end, self.last_change + MIN_DEGRADED_S)
        self.sleep(max(0.0, end - self.clock()))
        return self.clock()

    def collect(self, jaeger: TraceReader, done: threading.Event) -> None:
        def work(_: None) -> None:
            position = self.begin
            while not done.wait(TRACE_PAUSE_S):
                until = self.clock() - LAG_S
                if until > position:
                    jaeger.read(position, until)
                    position = until

        self.guarded(work, None)

    def write_as_customer(self, message: Message, done: threading.Event) -> None:
        def work(_: None) -> None:
            if done.wait(max(0.0, self.begin + message.at - self.clock())):
                return
            while not done.wait(message.every):
                # The gateway may be replaced or broken. A customer tries again.
                with suppressed(), self.doors.shop() as shop:
                    send(shop, message)

        self.guarded(work, None)

    # After

    def fix(self) -> list[Change]:
        return [
            change
            for cause in self.plan.causes
            for operation in cause.fix
            for change in self.stage.do(operation)
        ]

    def wait_for_recovery(self, span: Span) -> bool:
        if not self.plan.causes:
            self.sleep(QUIET_AFTER_S)
            return True
        limit = self.clock() + RECOVERY_LIMIT_S
        while self.clock() < limit:
            self.sleep(10)
            now = self.clock()
            if now - span.end < 70:
                continue
            with self.doors.store("prometheus") as prometheus:
                if impact.is_well(prometheus, span.start, self.onsets[0], now):
                    return True
        return False

    def alert(self, prometheus: HttpClient, span: Span) -> Alert:
        onset = self.onsets[0]
        if impact.fired_alerts(prometheus, span.start, onset):
            raise Rejected(Reason.EARLY_ALERT)
        fired = impact.fired_alerts(prometheus, onset, span.end)
        if not fired:
            seen = impact.measure(prometheus, span.start, onset, span.end)
            raise Rejected(Reason.NO_ALERT, seen.model_dump_json())
        targets = {
            Objective(item.id): impact.Target(
                ComponentId(item.service), item.target, item.summary
            )
            for item in objectives.load().objectives
        }
        return impact.make_alert(prometheus, new_incident_id(), fired[0], targets)

    def read_tables(self, span: Span, jaeger: TraceReader) -> Tables:
        names = PodNames()
        start, end = span.start, span.end
        with self.doors.store("prometheus") as prometheus:
            tables = Tables(
                metrics=read_metrics(prometheus, start, end),
                recovery=read_metrics(prometheus, end + 1, self.clock()),
                k8s=read_states(prometheus, start, end, names),
            )
        with self.doors.store("loki") as loki:
            tables.logs = read_logs(loki, start, end)
            tables.k8s += read_events(loki, start, end, names)
        tables.traces = jaeger.rows(start, end)
        tables.changes = read_changes(self.doors.changes(), start, end)
        sizes = {name: len(rows) for name, rows in vars(tables).items()}
        print(f"  rows: {sizes}", flush=True)
        if missing := missing_metrics(tables.metrics):
            print(f"  metrics without any value: {', '.join(missing)}", flush=True)
        check_names(tables)
        return tables

    def label(self, incident_id: str, measured: Impact | None) -> Label:
        causes = self.plan.causes
        return Label(
            incident_id=incident_id,
            kind=self.plan.kind,
            faults=tuple(
                InjectedFault(
                    fault_id=cause.fault_id,
                    component_id=cause.target,
                    onset=datetime.fromtimestamp(onset, UTC),
                    severity=cause.severity,
                )
                for cause, onset in zip(causes, self.onsets, strict=False)
            ),
            paths=tuple(dict.fromkeys(path for c in causes for path in c.paths)),
            accepted_actions=tuple(unique(a for c in causes for a in c.accepted)),
            decoy_change_ids=tuple(change.id for change in self.harmless),
            impact=measured,
            seed=self.plan.seed,
        )

    def check(self, folder: Path, fix: Sequence[str]) -> None:
        problems = check_bundle(
            folder,
            words=revealing_words,
            passwords=self.doors.passwords(),
            hidden_changes=fix,
            must_run=list(BASELINES.values()),
        )
        if problems:
            shutil.rmtree(folder)
            detail = "\n".join(f"{reason.value}: {text}" for reason, text in problems)
            raise Rejected(problems[0][0], detail)


@dataclass(frozen=True)
class Reopened:
    """Opens the door again for each question. An old tunnel may have died."""

    doors: Doors
    name: str

    def get(self, path: str, **query: str | int) -> Any:  # noqa: ANN401
        with self.doors.store(self.name) as client:
            return client.get(path, **query)

    def request(self, method: str, path: str) -> Answer:
        with self.doors.store(self.name) as client:
            return client.request(method, path)


@contextmanager
def suppressed() -> Iterator[None]:
    try:
        yield
    except LabError:
        return


def unique[T](items: Iterator[T]) -> list[T]:
    """Leave out repeated ones. An action can't be hashed, because it holds a dict."""
    found: list[T] = []
    for item in items:
        if item not in found:
            found.append(item)
    return found


def _query(text: str) -> str:
    return urlencode({"q": text})


def send(shop: HttpClient, message: Message) -> None:
    """Do what a customer can do, with a text in the place of the usual one."""
    match message.place:
        case Place.SEARCH:
            shop.request("GET", f"/api/products?{_query(message.text)}")
        case Place.BROWSER:
            headers = {"User-Agent": message.text}
            shop.request("GET", "/api/products?q=milk", headers=headers)
        case Place.NOTE:
            cart = str(uuid4())
            shop.request("PUT", f"/api/carts/{cart}/items/P00301", {"quantity": 1})
            shop.request(
                "POST",
                "/api/orders",
                {"cart_id": cart, "delivery_note": message.text},
                {"Idempotency-Key": uuid4().hex},
            )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record(recording: Recording) -> Outcome:
    """Run it, and always return what became of it."""
    plan, begin = recording.plan, time.monotonic()
    incident_id: str | None = None
    reason: Reason | None = None
    detail = ""
    try:
        incident_id = recording.run()
    except Rejected as rejected:
        reason, detail = rejected.reason, rejected.detail
    except Exception:  # noqa: BLE001  (a crash is an outcome too)
        reason, detail = Reason.CRASHED, traceback.format_exc()
    finally:
        with suppressed():
            recording.stage.close()
    if reason is None:
        print("Accepted.")
    else:
        # Here the reason is safe to show, because no reason names a type.
        print(f"Rejected at '{recording.step}': {reason.value}.")
        if plan.split in OPEN:
            with plain_output():
                print(FAULT_ID.sub("F??", detail))
        else:
            print("The details are in the artifact with the labels.")
    made = recording.out
    bundle = made / "bundles" / str(incident_id) / "manifest.json"
    label = made / PRIVATE / "labels" / f"{incident_id}.json"
    return Outcome(
        split=plan.split.value,
        seed=plan.seed,
        number=plan.number,
        incident_id=incident_id,
        reason=reason,
        manifest_sha256=sha256(bundle) if incident_id else None,
        label_sha256=sha256(label) if incident_id else None,
        detail=detail[-2000:],
        minutes=round((time.monotonic() - begin) / 60, 1),
    )


def allowed(split: Split) -> None:
    """Test incidents wait until the agent is finished, so nobody can tune with them."""
    if split is Split.TEST:
        raise SystemExit("incident: the test split isn't recorded yet")


def numbers(split: Split, count: int, chosen: str) -> list[int]:
    size = len(slots(split))
    if chosen:
        found = sorted({int(part) for part in chosen.replace(" ", "").split(",")})
    else:
        found = list(range(min(count, size) if count else size))
    if not found or not 0 <= found[0] <= found[-1] < size:
        raise SystemExit(f"incident: {split} has the numbers 0 to {size - 1}")
    return found


def show(text: str) -> None:
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(f"## Recorded incidents\n\n{text}\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="incident.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "record", "report"):
        command = commands.add_parser(name)
        command.add_argument("--split", type=Split, required=True, choices=list(Split))
        command.add_argument("--seed", type=int, required=True)
        if name == "plan":
            command.add_argument("--count", type=int, default=0)
            command.add_argument("--numbers", default="")
            continue
        command.add_argument("--out", type=Path, required=True)
        if name == "record":
            command.add_argument("--number", type=int, required=True)
        else:
            command.add_argument("--numbers", required=True)
    arguments = parser.parse_args()
    allowed(arguments.split)
    match arguments.command:
        case "plan":
            found = numbers(arguments.split, arguments.count, arguments.numbers)
            line = f"numbers={json.dumps(found)}"
            print(line)
            if output := os.environ.get("GITHUB_OUTPUT"):
                with Path(output).open("a", encoding="utf-8") as file:
                    file.write(f"{line}\n")
        case "record":
            lab = Lab()
            plan = make_plan(arguments.split, arguments.seed, arguments.number)
            made = Recording(plan, Stage(lab), ClusterDoors(lab), arguments.out)
            outcome = record(made)
            folder = arguments.out / PRIVATE / "outcomes"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{outcome.number}.json"
            path.write_text(outcome.model_dump_json(indent=2), encoding="utf-8")
            # A rejected one is a result. A crash is a failure of the job.
            sys.exit(1 if outcome.reason is Reason.CRASHED else 0)
        case "report":
            files = sorted(arguments.out.rglob("outcomes/*.json"))
            made_of = [Outcome.model_validate_json(f.read_bytes()) for f in files]
            result = report(json.loads(arguments.numbers), made_of)
            show(result.table())
            if result.again:
                listed = ",".join(str(number) for number in result.again)
                show(f"To record the rejected ones again: numbers {listed}, new seed.")
            # In the dataset a rejected incident is a result. In a pull request it means
            # that the way from end to end is broken.
            broken = {Reason.CRASHED, Reason.LOST} & set(result.reasons)
            if broken or (arguments.split is Split.SAMPLE and result.rejected):
                sys.exit("incident: not every incident was recorded, see the table")


if __name__ == "__main__":
    main()
