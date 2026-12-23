"""The runbooks say how to check things, and give no answer away (LAB-13, PRD 6.6)."""

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st
from memory_backend import MemoryBackend
from shop_words import revealing_words
from tool_incident import incident

from nightshift_telemetry.answer import MAX_TOKENS, estimate_tokens
from nightshift_telemetry.toolbox import TOOLS, Toolbox
from nightshift_telemetry.tools.runbooks import sections

TEXT = "\n".join(f"{s.runbook}\n{s.title}\n{s.text}" for s in sections())
# Words that would point at a held-out type, from PRD section 5.2.
HELD_OUT = (
    r"network polic", r"\bpolicy\b", r"message field", r"\bproducer", r"schema",
    r"transaction", r"\block(s|ed|ing)?\b", r"readiness", r"\bprobe",
)  # fmt: skip


def test_there_are_runbooks_with_sections() -> None:
    assert len(sections()) >= 12
    assert len({section.runbook for section in sections()}) >= 8
    assert all(section.title and section.text for section in sections())


def test_they_reveal_no_fault() -> None:
    assert not revealing_words(TEXT)
    for pattern in HELD_OUT:
        assert not re.search(pattern, TEXT, re.IGNORECASE), pattern


def test_they_never_tell_the_reader_what_to_do_to_the_system() -> None:
    """The fixes belong to the fixed list of actions, and to a human."""
    assert not re.search(
        r"roll ?back|revert|restart (it|the)|scale (up|the)|kubectl|https?:|`",
        TEXT,
        re.I,
    )


def test_they_only_name_tools_that_exist() -> None:
    named = set(re.findall(r"\b(?:get|find|search|query|list|compare)_[a-z_]+", TEXT))
    assert named
    assert named <= set(TOOLS)


@pytest.mark.parametrize(
    ("query", "runbook"),
    [
        ("slow requests latency", "Checking latency"),
        ("which release changed", "Checking changes"),
        ("pod restarts", "Checking pods"),
        ("consumer lag on the queue", "Checking the cache and the queue"),
        ("payment provider errors", "Checking an outside provider"),
        ("no data for a service", "When telemetry is missing"),
    ],
)
def test_a_search_finds_the_right_runbook(query: str, runbook: str) -> None:
    result = Toolbox(MemoryBackend(incident())).call(
        "search_runbooks", {"query": query}
    )
    assert f'"runbook":"{runbook}"' in result.content.split('"section"')[0]


@given(st.text(min_size=3, max_size=200))
def test_any_query_gives_a_short_answer_without_an_echo(query: str) -> None:
    result = Toolbox(MemoryBackend(incident())).call(
        "search_runbooks", {"query": query}
    )
    assert estimate_tokens(result.content) <= MAX_TOKENS
    assert not result.cut
