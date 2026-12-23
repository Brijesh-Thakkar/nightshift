"""Steps are saved before the next one starts, and never twice (AGT-10)."""

from pathlib import Path

import pytest

from nightshift_agent.steps import CallLost, Checked, Ended, Record, Waited
from nightshift_agent.store import (
    FileStore,
    Journal,
    MemoryStore,
    RunStore,
    StoreError,
)


@pytest.fixture(params=["memory", "file"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> RunStore:
    return MemoryStore() if request.param == "memory" else FileStore(tmp_path / "runs")


def record(index: int, seconds: float = 0.0) -> Record:
    return Record(index=index, elapsed=index * 1.5, step=Waited(seconds=seconds))


def test_records_come_back_in_order(store: RunStore) -> None:
    assert store.load("run-1") == ()
    for index in range(3):
        store.append("run-1", record(index, index))
    assert store.load("run-1") == tuple(record(i, i) for i in range(3))
    assert store.load("run-2") == ()


def test_a_step_is_never_written_twice(store: RunStore) -> None:
    """Two workers on one run would clash here, instead of mixing their steps."""
    store.append("run-1", record(0))
    for index in (0, 2):
        with pytest.raises(StoreError, match="step"):
            store.append("run-1", record(index))


@pytest.mark.parametrize("name", ["", "../x", "a/b", ".hidden", "A", "x" * 101])
def test_a_run_id_is_a_plain_name(store: RunStore, name: str) -> None:
    with pytest.raises(StoreError, match="run ID"):
        store.append(name, record(0))


def test_a_half_written_line_is_dropped(tmp_path: Path) -> None:
    """The process was killed while it wrote, so that step never finished."""
    store = FileStore(tmp_path)
    store.append("run-1", record(0))
    store.append("run-1", record(1))
    path = tmp_path / "run-1.jsonl"
    data = path.read_bytes()
    path.write_bytes(data[:-5])
    assert FileStore(tmp_path).load("run-1") == (record(0),)
    FileStore(tmp_path).append("run-1", record(1, 9))
    assert FileStore(tmp_path).load("run-1") == (record(0), record(1, 9))


def test_a_damaged_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "run-1.jsonl").write_text('{"index": 0}\n', encoding="utf-8")
    with pytest.raises(StoreError, match="damaged"):
        FileStore(tmp_path).load("run-1")


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_saved_step_is_not_done_again(store: RunStore) -> None:
    clock = Clock()
    done = []

    def work() -> Checked:
        done.append(1)
        clock.now += 2
        return Checked(reasons=("x",))

    first = Journal(store, "run-1", clock)
    assert first.step(Checked, work).reasons == ("x",)
    assert (first.elapsed, first.replaying) == (2, False)
    clock.now += 1000  # The time between two processes isn't working time.
    second = Journal(store, "run-1", clock)
    assert second.replaying
    assert second.step(Checked, work).reasons == ("x",)
    assert (len(done), second.elapsed, second.replaying) == (1, 2, False)
    second.step(Checked, work)
    assert (len(done), second.elapsed) == (2, 4)


def test_another_step_than_the_saved_one_is_an_error(store: RunStore) -> None:
    Journal(store, "run-1", Clock()).step(CallLost, CallLost)
    journal = Journal(store, "run-1", Clock())
    assert journal.next_is(CallLost)
    assert not journal.next_is(Ended)
    with pytest.raises(StoreError, match="call_lost"):
        journal.step(Checked, lambda: Checked(reasons=()))
