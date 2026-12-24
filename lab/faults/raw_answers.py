"""Keeps the raw answers of the stores, so a failure can be repeated without a cluster.

A recording takes twenty minutes, and most of its mistakes are in the last seconds: a
name, a label, a format. So for the sample and the pilot, `Kept` stands between the
recording and the lab and remembers every answer. After a failure they go into one zip
file, without the lab's passwords and with a limited size. `Saved` reads the file, and
answers the same questions again.

Nothing of the dataset is ever kept, because the answers show what an incident is about.
"""

import base64
import json
import re
import threading
import zipfile
import zlib
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, Self
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, ValidationError

from changes import Change
from kubectl import Answer, HttpClient, LabError
from nightshift_faults.plan import Split

# Of the finished file, and of what is held in memory while the recording runs.
MAX_BYTES = 40_000_000
MAX_HELD = 200_000_000
# For each answer the zip file lists its name twice, and `about.json` its address.
LISTING_BYTES = 400
ABOUT = "about.json"
# In the place of every password. The secret check of a repetition looks for it.
PASSWORD = "[LAB-PASSWORD]"  # noqa: S105  (it replaces one)
IN_ADDRESS = re.compile(r"(?<=://)([^\s/@:\"\\]*):[^\s/@\"\\]+(?=@)")

type Store = Literal["prometheus", "loki", "jaeger"]
type Question = tuple[str, str]  # The store and the address.


class RawError(RuntimeError):
    """The file can't be used."""


class Doors(Protocol):
    """Ways into the lab: the three stores, the shop, its change log and passwords."""

    def store(self, name: str) -> AbstractContextManager[HttpClient]: ...
    def shop(self) -> AbstractContextManager[HttpClient]: ...
    def changes(self) -> list[Change]: ...
    def passwords(self) -> list[str]: ...


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Entry(Strict):
    store: Store
    address: str
    status: int
    file: str


class Facts(Strict):
    """What the recording knew when it failed. The times are in seconds since 1970."""

    split: Split
    seed: int
    number: int
    step: str
    reason: str
    begin: float
    end: float
    onsets: tuple[float, ...]
    recovered: bool
    read_at: float
    trace_reads: tuple[tuple[float, float], ...]
    fix: tuple[str, ...]
    harmless: tuple[str, ...]
    changes: tuple[Change, ...] = ()
    answers: tuple[Entry, ...] = ()
    left_out: int = 0


@dataclass(frozen=True)
class KeptClient(HttpClient):
    """Asks the real store, and hands over each answer. `get` uses `request` too."""

    inner: HttpClient
    note: Callable[[str, Answer], None]

    def request(self, method: str, path: str, *more: object, **named: object) -> Answer:
        answer = self.inner.request(method, path, *more, **named)  # type: ignore[arg-type]
        self.note(path, answer)
        return answer


@dataclass
class Kept:
    """The doors of the lab, with a memory."""

    doors: Doors
    answers: dict[Question, tuple[int, bytes]] = field(default_factory=dict)
    changed: tuple[Change, ...] = ()
    held: int = 0
    left_out: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    @contextmanager
    def store(self, name: str) -> Iterator[HttpClient]:
        def note(address: str, answer: Answer) -> None:
            self.note((name, address), answer)

        with self.doors.store(name) as client:
            yield KeptClient(0, client, note)

    def note(self, question: Question, answer: Answer) -> None:
        packed = zlib.compress(answer.body, 6)
        with self.lock:
            _, before = self.answers.pop(question, (0, b""))
            self.held += len(packed) - len(before)
            if self.held > MAX_HELD:
                self.held -= len(packed)
                self.left_out += 1
                return
            self.answers[question] = (answer.status, packed)

    def shop(self) -> AbstractContextManager[HttpClient]:
        return self.doors.shop()

    def changes(self) -> list[Change]:
        found = self.doors.changes()
        self.changed = tuple(found)
        return found

    def passwords(self) -> list[str]:
        return self.doors.passwords()

    def write(self, path: Path, facts: Facts, passwords: Collection[str]) -> None:
        """Write one file. The traces come last, because they are the largest part."""
        if not any(passwords):
            raise RawError("the lab's passwords aren't known, so none can be left out")
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".part")
        try:
            self._fill(unfinished, facts, passwords)
            if unfinished.stat().st_size > MAX_BYTES:
                raise RawError("the file would be too large")
            unfinished.replace(path)
        finally:
            unfinished.unlink(missing_ok=True)

    def _fill(self, path: Path, facts: Facts, passwords: Collection[str]) -> None:
        entries: list[Entry] = []
        left_out = self.left_out
        known = facts.model_copy(update={"changes": self.changed})
        listing = len(known.model_dump_json()) + LISTING_BYTES
        order = ("prometheus", "loki", "jaeger")
        questions = sorted(self.answers, key=lambda q: order.index(q[0]))
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as file:
            for number, (store, address) in enumerate(questions):
                status, packed = self.answers[store, address]
                assert file.fp is not None  # noqa: S101
                more = LISTING_BYTES + len(address)
                if file.fp.tell() + len(packed) + listing + more > MAX_BYTES:
                    left_out += 1
                    continue
                listing += more
                name = f"{store}/{number:05}.json"
                body = zlib.decompress(packed).decode("utf-8", errors="replace")
                file.writestr(name, without(body, passwords))
                entries.append(
                    Entry(store=store, address=address, status=status, file=name)
                )
            about = known.model_copy(
                update={"answers": tuple(entries), "left_out": left_out}
            )
            file.writestr(ABOUT, without(about.model_dump_json(), passwords))


def without(text: str, passwords: Collection[str]) -> str:
    """Replace the lab's passwords in every way that an answer could write them."""
    for password in filter(None, passwords):
        encoded = base64.b64encode(password.encode()).decode()
        for form in (
            password, json.dumps(password)[1:-1], quote(password, safe=""), encoded,
        ):  # fmt: skip
            text = text.replace(form, PASSWORD)
    return IN_ADDRESS.sub(rf"\1:{PASSWORD}", text)


@dataclass(frozen=True)
class SavedClient(HttpClient):
    name: str
    saved: Saved

    def request(self, method: str, path: str, *_: object, **__: object) -> Answer:
        return self.saved.answer(self.name, path)


@dataclass
class Saved:
    """The doors of a lab that is gone. It knows only what the recording asked."""

    file: zipfile.ZipFile
    facts: Facts
    index: dict[Question, Entry]
    unasked: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, path: Path) -> Self:
        try:
            file = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as error:
            raise RawError(f"{path} can't be read: {error}") from None
        try:
            facts = Facts.model_validate_json(file.read(ABOUT))
        except KeyError, ValidationError:
            file.close()
            raise RawError(f"{path} isn't from this version of the recorder") from None
        return cls(file, facts, {(e.store, e.address): e for e in facts.answers})

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.file.close()

    def answer(self, store: str, address: str) -> Answer:
        """Return the answer, or an empty one and remember that it is missing."""
        if entry := self.index.get((store, address)):
            return Answer(entry.status, self.file.read(entry.file))
        self.unasked.append(f"{store} {address}")
        if store == "jaeger":
            return Answer(404, b"{}")
        return Answer(200, b'{"data": {"result": []}}')

    @contextmanager
    def store(self, name: str) -> Iterator[HttpClient]:
        yield SavedClient(0, name, self)

    def shop(self) -> AbstractContextManager[HttpClient]:
        raise LabError("there is no shop in a repetition")

    def changes(self) -> list[Change]:
        return list(self.facts.changes)

    def passwords(self) -> list[str]:
        return [PASSWORD]
