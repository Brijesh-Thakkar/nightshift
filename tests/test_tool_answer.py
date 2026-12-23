"""Every result fits its limit, and says so when it was cut (AGT-02)."""

import json

from hypothesis import given
from hypothesis import strategies as st

from nightshift_telemetry.answer import (
    MAX_TOKENS,
    Answer,
    Status,
    estimate_tokens,
    render,
)

ROWS = st.lists(
    st.dictionaries(
        st.sampled_from(["service", "count", "text"]),
        st.integers() | st.text(max_size=60) | st.none(),
    ),
    max_size=200,
)


def test_the_estimate_is_cautious() -> None:
    """Each digit and sign counts, because some models split them all."""
    assert estimate_tokens("") == 0
    assert estimate_tokens("latency") == 3
    assert estimate_tokens("2026-12-21") == 10
    assert estimate_tokens('{"a":1}') == 7
    assert estimate_tokens("a b") == 2
    assert estimate_tokens("\u0436") == 2


@given(st.text(max_size=300))
def test_the_estimate_is_at_least_a_third_of_the_visible_bytes(text: str) -> None:
    visible = "".join(text.split()).encode("utf-8", "replace")
    assert estimate_tokens(text) >= len(visible) / 3 - 1


@given(ROWS)
def test_a_result_never_exceeds_its_limit_in_silence(
    rows: list[dict[str, object]],
) -> None:
    answer = Answer(Status.INFO, "Some rows.", {"a": 1}, rows)
    text, cut = render("ev_001", answer)
    assert estimate_tokens(text) <= MAX_TOKENS
    shown = json.loads(text)
    kept = shown.get("rows", [])
    assert kept == rows[: len(kept)]
    assert cut == (len(kept) < len(rows))
    assert ("cut_short" in shown) == cut


def test_a_cut_result_says_how_much_is_missing() -> None:
    rows: list[dict[str, object]] = [{"n": n} for n in range(1000)]
    text, cut = render("ev_001", Answer(Status.INFO, "Rows.", {}, rows, hint="Ask X."))
    shown = json.loads(text)
    kept = len(shown["rows"])
    assert cut
    assert kept > 50
    assert shown["cut_short"] == f"Showing {kept} of 1000 rows. Ask X."


def test_as_many_rows_as_possible_are_kept() -> None:
    rows: list[dict[str, object]] = [{"n": n} for n in range(1000)]
    text, _ = render("ev_001", Answer(Status.INFO, "Rows.", {}, rows))
    assert estimate_tokens(text) > MAX_TOKENS - 20


def test_huge_facts_are_dropped_and_reported() -> None:
    text, cut = render("ev_001", Answer(Status.INFO, "F.", {"x": "y" * 9000}, []))
    assert cut
    assert estimate_tokens(text) <= MAX_TOKENS
    assert "cut_short" in json.loads(text)


def test_the_hash_covers_rows_that_were_cut() -> None:
    rows: list[dict[str, object]] = [{"n": n} for n in range(1000)]
    one = Answer(Status.INFO, "Rows.", {}, rows)
    two = Answer(Status.INFO, "Rows.", {}, [*rows[:-1], {"n": -1}])
    assert render("ev_001", one) == render("ev_001", two)
    assert one.sha256() != two.sha256()
    assert one.sha256() == Answer(Status.INFO, "Rows.", {}, list(rows)).sha256()
