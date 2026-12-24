"""Save each step before the next one starts, and continue after a crash (AGT-10).

The loop always runs from its beginning. A step that was saved isn't done again: the
journal returns what it gave the first time. So a resumed run takes the same path and
builds the same conversation, and it pays for no finished step twice.

A Postgres version comes with the worker. It also needs a lease (AGT-11), which these
two don't have.
"""

import os
import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, cast

from pydantic import ValidationError

from nightshift_agent.steps import Record, Step
from nightshift_core.model import StrictModel

_RUN_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")


class StoreError(Exception):
    """The saved steps don't fit this run. It isn't safe to continue."""


class RunStore(Protocol):
    def load(self, run_id: str) -> tuple[Record, ...]:
        """Return all saved steps, in order."""
        ...

    def append(self, run_id: str, record: Record) -> None:
        """Save the next step for good. Refuses any index but the next one."""
        ...


class MemoryStore:
    def __init__(self) -> None:
        self._runs: dict[str, list[str]] = defaultdict(list)

    def load(self, run_id: str) -> tuple[Record, ...]:
        lines = self._runs[_checked(run_id)]
        return tuple(Record.model_validate_json(line) for line in lines)

    def append(self, run_id: str, record: Record) -> None:
        lines = self._runs[_checked(run_id)]
        _must_be_next(record, len(lines))
        lines.append(record.model_dump_json(by_alias=True))


class FileStore:
    """One file for each run, with one JSON line for each step."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def load(self, run_id: str) -> tuple[Record, ...]:
        try:
            return tuple(map(Record.model_validate_json, self._lines(run_id)))
        except ValidationError:
            raise StoreError(f"the saved steps of {run_id} are damaged") from None

    def append(self, run_id: str, record: Record) -> None:
        lines = self._lines(run_id)
        _must_be_next(record, len(lines))
        self._folder.mkdir(parents=True, exist_ok=True)
        with self._path(run_id).open("r+b" if lines else "wb") as file:
            # This also removes a line that a crash cut off.
            file.seek(sum(map(len, lines)))
            file.write(record.model_dump_json(by_alias=True).encode() + b"\n")
            file.truncate()
            file.flush()
            os.fsync(file.fileno())

    def _lines(self, run_id: str) -> list[bytes]:
        path = self._path(run_id)
        if not path.exists():
            return []
        lines = path.read_bytes().splitlines(keepends=True)
        return [line for line in lines if line.endswith(b"\n")]

    def _path(self, run_id: str) -> Path:
        return self._folder / f"{_checked(run_id)}.jsonl"


class Journal:
    def __init__(
        self, store: RunStore, run_id: str, clock: Callable[[], float]
    ) -> None:
        self._store = store
        self._run_id = run_id
        self._clock = clock
        self._saved = store.load(run_id)
        self._next = 0
        self._started = clock()
        self._before = self._saved[-1].elapsed if self._saved else 0.0
        self.elapsed = 0.0  # When the last step was saved, in seconds of work.

    @property
    def replaying(self) -> bool:
        return self._next < len(self._saved)

    @property
    def now(self) -> float:
        """Seconds of work until this moment. `elapsed` is about the last step."""
        return self._before + self._clock() - self._started

    def next_is(self, kind: type[StrictModel]) -> bool:
        return self.replaying and isinstance(self._saved[self._next].step, kind)

    def step[S: StrictModel](self, kind: type[S], do: Callable[[], S]) -> S:
        """Return the saved step, or do it now and save it."""
        result: S
        if self.replaying:
            record = self._saved[self._next]
            saved = record.step
            if not isinstance(saved, kind):
                raise StoreError(
                    f"step {record.index} of {self._run_id} is {saved.kind},"
                    " which doesn't fit. Was it started by another version?"
                )
            result = saved
        else:
            result = do()
            record = Record(
                index=self._next, elapsed=self.now, step=cast("Step", result)
            )
            self._store.append(self._run_id, record)
        self._next += 1
        self.elapsed = record.elapsed
        return result


def _checked(run_id: str) -> str:
    if not _RUN_ID.fullmatch(run_id):
        raise StoreError("a run ID has only small letters, digits, - and _")
    return run_id


def _must_be_next(record: Record, expected: int) -> None:
    if record.index != expected:
        raise StoreError(f"step {record.index} was refused, step {expected} is next")
