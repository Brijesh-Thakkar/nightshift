"""search_runbooks: a simple word search in the reviewed files next to this package.

PRD section 4.3 allows full-text search in Postgres. Searching in the process gives the
same results in replay without a database. The files change only by review.
"""

import math
import re
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Annotated

from pydantic import Field

from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import Answer, Row, Status
from nightshift_telemetry.tools.incident import Incident

TOP = 3
TITLE_WEIGHT = 3
_WORD = re.compile(r"[a-z]{3,}")
_COMMON = frozenset(
    "and are can check checking does for from has have how its look not that the then"
    " this was what when where which why with".split()
)


class SearchRunbooks(StrictModel):
    query: Annotated[str, Field(min_length=3, max_length=200)]


@dataclass(frozen=True)
class Section:
    runbook: str
    title: str
    text: str

    @property
    def weights(self) -> dict[str, int]:
        """Count each word. One in a title counts more."""
        found: dict[str, int] = {}
        for text, weight in (
            (f"{self.runbook} {self.title}", TITLE_WEIGHT),
            (self.text, 1),
        ):
            for word in words(text):
                found[word] = found.get(word, 0) + weight
        return found


def words(text: str) -> list[str]:
    """Return the words in lower case, without a plural s."""
    found = [w for w in _WORD.findall(text.lower()) if w not in _COMMON]
    return [w[:-1] if w.endswith("s") and not w.endswith("ss") else w for w in found]


@cache
def sections() -> tuple[Section, ...]:
    found = []
    folder = files("nightshift_telemetry").joinpath("runbooks")
    for file in sorted(folder.iterdir(), key=lambda item: item.name):
        head, *parts = file.read_text(encoding="utf-8").split("\n## ")
        runbook = head.strip().removeprefix("# ")
        for part in parts:
            title, _, text = part.partition("\n")
            found.append(Section(runbook, title.strip(), " ".join(text.split())))
    return tuple(found)


def search_runbooks(incident: Incident, arguments: SearchRunbooks) -> Answer:
    wanted = set(words(arguments.query))
    weights = [(section, section.weights) for section in sections()]
    scores = []
    for section, found in weights:
        score = 0.0
        for word in wanted & set(found):
            holders = sum(word in other for _, other in weights)
            # Rare words say more, and repeating one adds less each time.
            score += math.log(1 + len(weights) / holders) * math.sqrt(found[word])
        if score:
            scores.append((-score, section.runbook, section.title, section))
    if not scores:
        topics = sorted({section.runbook for section in sections()})
        return Answer(
            Status.INFO, "No runbook matches these words.", {"runbooks": topics}
        )
    rows: list[Row] = [
        {"runbook": s.runbook, "section": s.title, "text": s.text}
        for *_, s in sorted(scores, key=lambda item: item[:3])[:TOP]
    ]
    return Answer(
        Status.INFO,
        "Reviewed advice on how to check. It knows nothing about this incident.",
        {},
        rows,
    )
