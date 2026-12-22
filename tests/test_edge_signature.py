"""The Python side of the shared signature examples. The edge tests read them too."""

import json
from pathlib import Path
from typing import TypedDict

import pytest

from nightshift_api.edge_signature import Reason, RefusedError, check_time, sign

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "packages" / "core" / "testdata" / "edge_signature.json"


class Example(TypedDict):
    name: str
    key: str
    timestamp: int
    method: str
    target: str
    body: str
    signature: str


def examples() -> list[Example]:
    found: list[Example] = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    return found


def test_there_are_examples_for_each_part() -> None:
    names = {example["name"] for example in examples()}
    assert {"empty body", "query string", "percent-encoding", "non-empty body"} <= names


@pytest.mark.parametrize("example", examples(), ids=lambda example: example["name"])
def test_matches_the_shared_example(example: Example) -> None:
    signature = sign(
        bytes.fromhex(example["key"]),
        str(example["timestamp"]).encode(),
        example["method"],
        example["target"].encode(),
        example["body"].encode(),
    )
    assert signature == example["signature"]


def test_the_window_includes_exactly_60_seconds() -> None:
    check_time(b"1000", 1060.0)
    check_time(b"1000", 940.0)
    with pytest.raises(RefusedError) as late:
        check_time(b"1000", 1060.1)
    with pytest.raises(RefusedError) as early:
        check_time(b"1000", 939.9)
    assert (late.value.reason, early.value.reason) == (
        Reason.EXPIRED,
        Reason.FROM_THE_FUTURE,
    )
