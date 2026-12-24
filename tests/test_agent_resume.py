"""Kill the process at every step, start again, and get the same run (AGT-10)."""

from pathlib import Path

import pytest
from agent_script import (
    CHANGES,
    LEDGER,
    MEASURE,
    NORMAL,
    WORK,
    Script,
    Turn,
    ask,
    edge,
    fake_gateway,
    is_review,
    new_toolbox,
    requests_of,
    review,
    submit,
)

from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import Message, Reply, Request
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import CallDone, CallLost, Record, RunResult, Stop
from nightshift_agent.store import FileStore, MemoryStore, RunStore


class Killed(BaseException):
    """Not an Exception, so nothing in the agent can catch it, like a real kill."""


class DyingStore:
    """Dies at one step, either just before or just after it is on the disk."""

    def __init__(self, inner: RunStore, step: int, *, saved: bool) -> None:
        self.inner, self.step, self.saved = inner, step, saved

    def load(self, run_id: str) -> tuple[Record, ...]:
        return self.inner.load(run_id)

    def append(self, run_id: str, record: Record) -> None:
        dies = record.index == self.step
        if not dies or self.saved:
            self.inner.append(run_id, record)
        if dies:
            raise Killed


BAD = submit(propagation=[edge("inventory", "checkout", "ev_077")])
# Parallel calls, a repeated call, a failed check, and a second reader.
TURNS: list[Turn] = [
    ask(LEDGER),
    ask(CHANGES, MEASURE, NORMAL, MEASURE),
    ask(BAD),
    ask(submit()),
]
READER = [review("weakened", 0.6)]


def run(gateway: Gateway, store: RunStore) -> RunResult:
    # The fake clock stands still, so times can be compared as well.
    return investigate(
        NIGHTSHIFT, gateway, new_toolbox(), store, "run-1",
        clock=lambda: 0.0, sleep=lambda seconds: None,
    )  # fmt: skip


def transcripts(*gateways: Gateway) -> dict[bool, tuple[Message, ...]]:
    """The longest conversation of the investigator and of the second reader."""
    found: dict[bool, tuple[Message, ...]] = {}
    for gateway in gateways:
        for request in requests_of(gateway):
            role = is_review(request)
            if len(request.messages) >= len(found.get(role, ())):
                found[role] = request.messages
    return found


def whole() -> tuple[RunResult, dict[bool, tuple[Message, ...]], tuple[Record, ...]]:
    gateway, store = fake_gateway(Script(TURNS, READER)), MemoryStore()
    result = run(gateway, store)
    return result, transcripts(gateway), store.load("run-1")


EXPECTED, TRANSCRIPT, RECORDS = whole()


def test_the_example_uses_every_part() -> None:
    assert EXPECTED.stop is Stop.ANSWERED
    kinds = {record.step.kind for record in RECORDS}
    assert kinds == {
        "started", "call_opened", "call_done", "tool_done", "checked", "ended",
    }  # fmt: skip


@pytest.mark.parametrize("saved", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("step", range(len(RECORDS)))
def test_killed_at_any_step(tmp_path: Path, step: int, saved: bool) -> None:
    store = FileStore(tmp_path)
    first = fake_gateway(Script(TURNS, READER))
    with pytest.raises(Killed):
        run(first, DyingStore(store, step, saved=saved))
    second = fake_gateway(Script(TURNS, READER))
    result = run(second, FileStore(tmp_path))

    assert transcripts(first, second) == TRANSCRIPT
    assert (result.stop, result.diagnosis) == (EXPECTED.stop, EXPECTED.diagnosis)
    assert (result.verification, result.reasons) == (
        EXPECTED.verification,
        EXPECTED.reasons,
    )
    # A finished step is never repeated. Only a call that was open can be lost.
    calls = len(requests_of(first)) + len(requests_of(second))
    records = store.load("run-1")
    lost = sum(isinstance(record.step, CallLost) for record in records)
    in_call = RECORDS[step].step.kind == ("call_opened" if saved else "call_done")
    assert lost == in_call
    # Killed after the answer came but before it was saved: that call is paid twice.
    # Nothing can prevent that, so the budget counts it.
    assert calls == len(EXPECTED.calls) + (in_call and not saved)
    done = sum(isinstance(record.step, CallDone) for record in records)
    assert done == len(EXPECTED.calls)
    assert (result.spent.cost_nano > EXPECTED.spent.cost_nano) is bool(lost)
    if not lost:
        assert result == EXPECTED


def test_a_process_that_always_dies_stops_costing_money() -> None:
    """Each lost call is charged in full, so the budget ends even this."""
    store = MemoryStore()

    def die(request: Request) -> Reply | CallFailed:
        raise Killed

    calls = 0
    for _ in range(100):
        gateway = fake_gateway(die)
        try:
            result = run(gateway, store)
        except Killed:
            calls += 1
        else:
            break
    assert result.stop is Stop.BUDGET_EXHAUSTED
    assert calls < 20


def test_a_wait_is_not_repeated() -> None:
    outage = CallFailed("HTTP 503 error", retry=True, maybe_charged=False)
    waits: list[float] = []

    def go(gateway: Gateway, store: RunStore) -> RunResult:
        return investigate(
            NIGHTSHIFT, gateway, new_toolbox(), store, "run-1",
            clock=lambda: 0.0, sleep=waits.append,
        )  # fmt: skip

    store = MemoryStore()
    first = fake_gateway(Script([outage], in_order=True))
    with pytest.raises(Killed):
        go(first, DyingStore(store, 4, saved=True))
    assert waits == [2]
    second = fake_gateway(Script([*WORK, ask(submit())]))
    result = go(second, store)
    assert (result.stop, waits) == (Stop.ANSWERED, [2])
    assert len(requests_of(first)) == 1


def test_two_processes_cannot_mix_their_steps() -> None:
    """The second one to write a step fails, and changes nothing."""
    store = MemoryStore()
    store_seen = DyingStore(store, 5, saved=True)
    with pytest.raises(Killed):
        run(fake_gateway(Script(TURNS, READER)), store_seen)
    before = store.load("run-1")
    with pytest.raises(Exception, match="step 5 was refused, step 6 is next"):
        store.append("run-1", before[5])
    assert store.load("run-1") == before
