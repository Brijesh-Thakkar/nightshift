"""One call: what is recorded about it, and how it is chosen (LLM-02, SEC-17)."""

import json
from pathlib import Path

import httpx2
import pytest

from nightshift_agent.budget import Budget, Limits, Role
from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.connect import GatewayError, connect
from nightshift_agent.gateway.estimate import Measured, prompt_tokens
from nightshift_agent.gateway.fake import FAKE_PRICE, FakeAdapter, answer
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import (
    CallResult,
    Effort,
    Ending,
    ModelTurn,
    Notice,
    Request,
    Results,
    UserText,
)
from nightshift_agent.gateway.prices import Provider, UnknownModel

KEY = "sk-" + "test-not-a-key"
REQUEST = Request(
    model="fake-1",
    effort=Effort.MEDIUM,
    max_output=100,
    system="s",
    tools=(),
    messages=(UserText(text="x"),),
)
HELD = Budget(Limits(), FAKE_PRICE).reserve_call(Role.INVESTIGATE, 50)


def test_a_call_is_recorded_completely() -> None:
    fake = FakeAdapter(lambda request: answer("hi", input=5, output=7, cache_read=9))
    attempt = Gateway(fake, "fake-1", price=FAKE_PRICE).attempt(REQUEST, HELD, 1, 30)
    assert attempt.reply is not None
    record = attempt.record
    assert (record.provider, record.model) == (Provider.FAKE, "fake-1")
    assert record.answered_by == "fake-1"
    assert (record.effort, record.max_output) == (Effort.MEDIUM, 100)
    assert (record.role, record.attempt) == (Role.INVESTIGATE, 1)
    assert record.tokens is not None
    assert (record.tokens.input, record.tokens.output) == (5, 7)
    assert record.tokens.cache_read == 9
    assert record.cost_nano == 5 * 100 + 9 * 10 + 7 * 500
    assert record.latency_ms >= 0
    assert (record.outcome, record.reason) == ("answer", "end")
    assert len(record.request_sha256) == 64


@pytest.mark.parametrize(("charged", "cost"), [(True, HELD.cost_nano), (False, 0)])
def test_a_failed_call_is_recorded_too(charged: bool, cost: int) -> None:
    problem = CallFailed("HTTP 500 x", retry=True, maybe_charged=charged, after=2)
    gateway = Gateway(FakeAdapter(lambda r: problem), "fake-1", price=FAKE_PRICE)
    attempt = gateway.attempt(REQUEST, HELD, 2, 30)
    assert attempt.reply is None
    assert (attempt.retry, attempt.maybe_charged, attempt.after) == (True, charged, 2)
    record = attempt.record
    assert (record.outcome, record.reason) == ("error", "HTTP 500 x")
    assert (record.cost_nano, record.tokens, record.attempt) == (cost, None, 2)


def test_a_model_needs_a_price_of_the_same_provider() -> None:
    fake = FakeAdapter(lambda request: answer("hi"))
    with pytest.raises(UnknownModel):
        Gateway(fake, "fake-1")
    with pytest.raises(UnknownModel):
        Gateway(fake, "claude-haiku-5-5")


# Estimates


def test_the_first_prompt_is_estimated_from_its_text() -> None:
    small = prompt_tokens(REQUEST, None)
    longer = REQUEST.model_copy(update={"system": "word " * 1000})
    assert prompt_tokens(longer, None) > small + 1900


def test_later_prompts_build_on_what_was_measured() -> None:
    turn = ModelTurn(blocks=({"type": "text", "text": "a" * 9000},))
    results = Results(results=(CallResult(call_id="1", name="a", content="b" * 300),))
    request = REQUEST.model_copy(
        update={"messages": (*REQUEST.messages, turn, results, Notice(text="c" * 30))}
    )
    first = prompt_tokens(request, None)
    known = prompt_tokens(request, Measured(messages=2, tokens=1000))
    assert first > 3000
    assert 1000 + 100 < known < 1000 + 300


# Choosing a model


def test_the_default_is_free() -> None:
    gateway = connect({"GEMINI_API_KEY": KEY})
    assert (gateway.model, gateway.effort) == ("gemini-3.5-flash-lite", Effort.MEDIUM)
    assert gateway.provider is Provider.GOOGLE


def test_claude_can_still_be_chosen() -> None:
    chosen = {"NIGHTSHIFT_LLM_MODEL": "claude-haiku-5-5", "ANTHROPIC_API_KEY": KEY}
    assert connect(chosen).provider is Provider.ANTHROPIC


def test_the_environment_chooses_the_model() -> None:
    chosen = {
        "NIGHTSHIFT_LLM_MODEL": "gemini-3.5-flash-lite",
        "NIGHTSHIFT_LLM_EFFORT": "low",
        "GEMINI_API_KEY": KEY,
    }
    gateway = connect(chosen)
    assert (gateway.provider, gateway.effort) == (Provider.GOOGLE, Effort.LOW)


@pytest.mark.parametrize(
    ("environment", "problem"),
    [
        ({}, "GEMINI_API_KEY"),
        ({"GEMINI_API_KEY": "  "}, "GEMINI_API_KEY"),
        ({"ANTHROPIC_API_KEY": KEY}, "GEMINI_API_KEY"),
        (
            {"NIGHTSHIFT_LLM_MODEL": "claude-haiku-5-5", "GEMINI_API_KEY": KEY},
            "ANTHROPIC_API_KEY",
        ),
        ({"NIGHTSHIFT_LLM_MODEL": "gpt", "ANTHROPIC_API_KEY": KEY}, "no price"),
        (
            {"NIGHTSHIFT_LLM_EFFORT": "all of it", "ANTHROPIC_API_KEY": KEY},
            "NIGHTSHIFT_LLM_EFFORT",
        ),
    ],
)
def test_a_wrong_environment_is_explained(
    environment: dict[str, str], problem: str
) -> None:
    with pytest.raises(GatewayError, match=problem) as error:
        connect(environment)
    assert KEY not in str(error.value)


# Record and replay


def reply_to(request: httpx2.Request) -> httpx2.Response:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": "made up for a test"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 3, "output_tokens": 4},
    }
    return httpx2.Response(200, json=body)


def test_recorded_calls_replay_without_a_key_or_a_network(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    request = REQUEST.model_copy(update={"model": "claude-haiku-5-5"})
    claude = {"NIGHTSHIFT_LLM_MODEL": "claude-haiku-5-5"}
    recording = connect(
        {**claude, "ANTHROPIC_API_KEY": KEY},
        record=path,
        network=httpx2.MockTransport(reply_to),
    )
    first = recording.attempt(request, HELD, 1, 30)
    assert KEY not in path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == 200
    second = connect(claude, replay=path).attempt(request, HELD, 1, 30)
    assert second.reply == first.reply
    assert second.reply is not None
    assert second.reply.ending is Ending.ANSWER
    # Another request isn't answered from the recording.
    other = connect(claude, replay=path).attempt(
        request.model_copy(update={"system": "other"}), HELD, 1, 30
    )
    assert (other.reply, other.retry) == (None, False)
