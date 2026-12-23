"""What a tool answers, and how it is cut to size (AGT-02, AGT-03).

AIOpsLab (https://arxiv.org/abs/2501.06706) found that agents drown in raw telemetry,
so a result is a small summary. OpenRCA 2.0 (https://arxiv.org/abs/2606.27154) found
that they read silence as normal, so "no data" has a status of its own.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

MAX_TOKENS = 1500
_CUT = "cut_short"
# Letters in threes, then every other visible character alone.
_PIECE = re.compile(r"[A-Za-z]{1,3}|[^\sA-Za-z]")


class Status(StrEnum):
    ANOMALY = "anomaly"
    NO_ANOMALY = "no_anomaly"
    NO_DATA = "no_data"
    INCONCLUSIVE = "inconclusive"  # There is data, but too little to judge.
    INFO = "info"  # Facts that are neither normal nor abnormal.


type Row = Mapping[str, object]


@dataclass(frozen=True)
class Answer:
    """`rows` come with the most important first, because the end may be cut."""

    status: Status
    finding: str
    facts: Mapping[str, object]
    rows: Sequence[Row] = ()
    hint: str = "Ask for a shorter window or a more specific filter."

    def sha256(self) -> str:
        """Hash the whole answer, before it is cut."""
        whole = [self.status, self.finding, self.facts, list(self.rows)]
        text = json.dumps(whole, sort_keys=True, allow_nan=False)
        return hashlib.sha256(text.encode()).hexdigest()


def estimate_tokens(text: str) -> int:
    """Return a cautious estimate, because no tokenizer is loaded.

    Words count one token for every three letters. Every digit and sign counts as
    one, and every byte of a character outside ASCII.
    """
    return sum(
        1 if piece.isascii() else len(piece.encode("utf-8", "replace"))
        for piece in _PIECE.findall(text)
    )


def compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def render(evidence_id: str, answer: Answer) -> tuple[str, bool]:
    """Return the text for the model, and whether anything was left out."""
    total = len(answer.rows)
    head: dict[str, object] = {
        "evidence_id": evidence_id,
        "status": answer.status,
        "finding": answer.finding,
    }

    def text(kept: int) -> str:
        body = {**head, **answer.facts}
        if total:
            body["rows"] = answer.rows[:kept]
        if kept < total:
            body[_CUT] = f"Showing {kept} of {total} rows. {answer.hint}"
        return compact(body)

    if estimate_tokens(text(total)) <= MAX_TOKENS:
        return text(total), False
    low, high = 0, total  # Between these is the largest number of rows that fits.
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_tokens(text(middle)) <= MAX_TOKENS:
            low = middle
        else:
            high = middle - 1
    if estimate_tokens(text(low)) <= MAX_TOKENS:
        return text(low), True
    return compact({**head, _CUT: f"The result is too large. {answer.hint}"}), True
