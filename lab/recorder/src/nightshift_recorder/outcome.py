"""What became of each planned incident, and the rejection rate (LAB-12).

Every number that was asked for counts. One without an outcome counts as failed, so an
incident can't disappear without anybody noticing.
"""

from collections import Counter
from collections.abc import Collection, Iterable
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from nightshift_core.model import IncidentId, Sha256, StrictModel


class Reason(StrEnum):
    """Why an incident is not used. None of them says what kind it was."""

    EARLY_ALERT = "an alert fired before anything was wrong"
    NO_ALERT = "no alert fired"
    WEAK = "customers hardly noticed"
    NOT_RECOVERED = "the shop didn't recover"
    INVALID = "the bundle isn't valid"
    TOO_LARGE = "the bundle can't be written"
    UNKNOWN_NAME = "a name isn't in the schema"
    WORD = "a word gives the answer away"
    SECRET = "it holds a secret"  # noqa: S105  (a sentence, not a secret)
    FIX_VISIBLE = "the fix can be seen"
    TOOL = "a tool gave an error"
    BASELINE = "a baseline crashed"
    CRASHED = "the recording itself failed"
    LOST = "there is no outcome"


class Outcome(StrictModel):
    """One file for each planned incident. `detail` is for the label's side only."""

    split: Annotated[str, Field(max_length=20)]
    seed: Annotated[int, Field(ge=0)]
    number: Annotated[int, Field(ge=0)]
    incident_id: IncidentId | None
    reason: Reason | None
    # Of the bundle's manifest, which has the hashes of its files, and of the label. So
    # a download can be checked, and a label can't be swapped for another one.
    manifest_sha256: Sha256 | None = None
    label_sha256: Sha256 | None = None
    detail: Annotated[str, Field(max_length=2000)] = ""
    minutes: Annotated[float, Field(ge=0)]

    @property
    def accepted(self) -> bool:
        return self.reason is None

    @model_validator(mode="after")
    def _an_accepted_one_has_an_id(self) -> Self:
        if self.accepted != (self.incident_id is not None):
            raise ValueError("an accepted incident, and no other, has an ID")
        hashes = {self.manifest_sha256 is not None, self.label_sha256 is not None}
        if hashes != {self.accepted}:
            raise ValueError("an accepted incident, and no other, has hashes")
        return self


class Report(StrictModel):
    planned: int
    accepted: int
    reasons: dict[Reason, int]
    # To record these again, start the workflow with these numbers and another seed.
    again: tuple[int, ...]

    @property
    def rejected(self) -> int:
        return self.planned - self.accepted

    @property
    def rejection_rate(self) -> float:
        return self.rejected / self.planned if self.planned else 0.0

    def table(self) -> str:
        """The summary for the log. It lists reasons without the incidents' numbers."""
        rows = [
            f"Planned: {self.planned}. Accepted: {self.accepted}. "
            f"Rejected: {self.rejected} ({self.rejection_rate:.0%}).",
            "",
            "| Reason | Incidents |",
            "|---|---|",
            *(
                f"| {reason.value} | {count} |"
                for reason, count in self.reasons.items()
            ),
        ]
        return "\n".join(rows) + "\n"


def report(planned: Collection[int], outcomes: Iterable[Outcome]) -> Report:
    by_number: dict[int, Outcome] = {}
    for outcome in outcomes:
        if outcome.number not in planned:
            raise ValueError("there is an outcome that nobody asked for")
        if outcome.number in by_number:
            raise ValueError("there are two outcomes for one incident")
        by_number[outcome.number] = outcome
    reasons: Counter[Reason] = Counter()
    again = []
    for number in sorted(planned):
        found = by_number.get(number)
        reason = Reason.LOST if found is None else found.reason
        if reason is not None:
            reasons[reason] += 1
            again.append(number)
    return Report(
        planned=len(planned),
        accepted=len(planned) - len(again),
        reasons=dict(reasons.most_common()),
        again=tuple(again),
    )
