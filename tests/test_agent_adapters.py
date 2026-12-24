"""Both SDKs, over a made-up HTTP server. No real provider is ever called."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import JsonValue

from nightshift_agent.gateway.adapter import Adapter, CallFailed
from nightshift_agent.gateway.claude import ClaudeAdapter
from nightshift_agent.gateway.gemini import GeminiAdapter
from nightshift_agent.gateway.messages import (
    CallResult,
    Effort,
    Ending,
    HarnessCall,
    Message,
    ModelTurn,
    Notice,
    Request,
    Results,
    ToolSpec,
    UserText,
)
from nightshift_agent.gateway.prices import Provider

KEY = "sk-" + "test-not-a-key"
TOOL = ToolSpec(
    name="look",
    description="Look at something.",
    parameters={
        "type": "object",
        "properties": {"at": {"type": "string"}},
        "required": ["at"],
        "additionalProperties": False,
    },
)
THINKING: dict[str, JsonValue] = {
    "type": "thinking",
    "thinking": "",
    "signature": "c2ln/+==",
}
CALL: dict[str, JsonValue] = {
    "type": "tool_use",
    "id": "toolu_1",
    "name": "look",
    "input": {"at": "x"},
}
PART: dict[str, JsonValue] = {
    "functionCall": {"id": "f1", "name": "look", "args": {"at": "x"}},
    "thoughtSignature": "c2lnbmF0dXJl",
}

type Handler = Callable[[httpx2.Request], httpx2.Response]


class Server:
    """Remembers what it was sent, and gives the same answer each time."""

    def __init__(self, answer: JsonValue, status: int = 200, **headers: str) -> None:
        self.answer, self.status = answer, status
        self.headers = {name.replace("_", "-"): v for name, v in headers.items()}
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=self.answer, headers=self.headers)

    @property
    def body(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.requests[-1].content)
        return found


def claude(handler: Handler) -> ClaudeAdapter:
    return ClaudeAdapter(KEY, httpx2.MockTransport(handler))


def gemini(handler: Handler) -> GeminiAdapter:
    return GeminiAdapter(KEY, httpx2.MockTransport(handler))


def message(
    *content: JsonValue, stop: str | None = "end_turn", **usage: int
) -> dict[str, JsonValue]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": list(content),
        "stop_reason": stop,
        "usage": {"input_tokens": 1, "output_tokens": 2, **usage},
    }


def candidate(
    *parts: JsonValue, finish: str = "STOP", **usage: int
) -> dict[str, JsonValue]:
    return {
        "candidates": [
            {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
        ],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2, **usage},
        "modelVersion": "gemini-3.5-flash-lite",
    }


def both(request: httpx2.Request) -> httpx2.Response:
    """A valid answer from either provider."""
    server = "anthropic" in request.url.host
    return httpx2.Response(200, json=message() if server else candidate({"text": "x"}))


def request(model: str = "claude-haiku-5-5", *extra: Message) -> Request:
    return Request(
        model=model,
        effort=Effort.MEDIUM,
        max_output=1234,
        system="Be careful.",
        tools=(TOOL,),
        messages=(UserText(text="Start."), *extra),
    )


HISTORY = (
    HarnessCall(call_id="opening_1", name="look"),
    Results(results=(CallResult(call_id="opening_1", name="look", content="{}"),)),
)
TWO_RESULTS = Results(
    results=(
        CallResult(call_id="toolu_1", name="look", content="one"),
        CallResult(call_id="toolu_2", name="look", content="no", is_error=True),
    )
)


# Claude


def test_claude_request() -> None:
    server = Server(message())
    other: JsonValue = {**CALL, "id": "toolu_2"}
    turn = ModelTurn(blocks=(THINKING, CALL, other, {"type": "novel", "x": [1]}))
    claude(server).send(
        request("claude-haiku-5-5", *HISTORY, turn, TWO_RESULTS, Notice(text="Hurry.")),
        30,
    )
    [sent] = server.requests
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    body = server.body
    assert body["model"] == "claude-haiku-5-5"
    assert body["max_tokens"] == 1234
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & body.keys()
    [tool] = body["tools"]
    assert (tool["strict"], tool["input_schema"]) == (True, TOOL.parameters)
    messages = body["messages"]
    assert [m["role"] for m in messages] == [
        "user", "assistant", "user", "assistant", "user", "system",
    ]  # fmt: skip
    assert messages[1]["content"] == [
        {"type": "tool_use", "id": "opening_1", "name": "look", "input": {}}
    ]
    assert messages[3]["content"] == list(turn.blocks)  # Unchanged, in order.
    # All results of one turn are in one message, with nothing else in it.
    assert messages[4]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "one"},
        {
            "type": "tool_result",
            "tool_use_id": "toolu_2",
            "content": "no",
            "is_error": True,
        },
    ]
    assert messages[5]["content"] == "Hurry."


def test_claude_reply_is_read_by_type() -> None:
    second = {**CALL, "id": "toolu_2"}
    text: JsonValue = {"type": "text", "text": "Let me look."}
    server = Server(
        message(
            THINKING, text, CALL, {"type": "novel"}, second,
            stop="tool_use", cache_read_input_tokens=30, cache_creation_input_tokens=4,
        )
    )  # fmt: skip
    reply = claude(server).send(request(), 30)
    assert reply.ending is Ending.TOOL_USE
    assert [call.call_id for call in reply.calls] == ["toolu_1", "toolu_2"]
    assert reply.calls[0].arguments == {"at": "x"}
    assert reply.text == "Let me look."
    assert reply.unknown_blocks == ("novel",)
    assert reply.blocks[0] == THINKING
    assert reply.blocks[3] == {"type": "novel"}
    tokens = reply.tokens
    assert (tokens.input, tokens.cache_read, tokens.cache_write) == (1, 30, 4)
    assert (tokens.output, reply.model) == (2, "claude-haiku-5-5")


@pytest.mark.parametrize(
    ("stop", "ending"),
    [
        ("tool_use", Ending.TOOL_USE),
        ("end_turn", Ending.ANSWER),
        ("stop_sequence", Ending.ANSWER),
        ("max_tokens", Ending.CUT_OFF),
        ("model_context_window_exceeded", Ending.CUT_OFF),
        ("refusal", Ending.REFUSAL),
        ("pause_turn", Ending.UNUSABLE),
        ("schema_enforcement_failed", Ending.UNUSABLE),
        ("something_new", Ending.UNUSABLE),
        (None, Ending.UNUSABLE),
    ],
)
def test_claude_stop_reasons(stop: str | None, ending: Ending) -> None:
    reply = claude(Server(message(CALL, stop=stop))).send(request(), 30)
    assert reply.ending is ending
    assert reply.reason == str(stop)
    # Tools are only ever run if the model really finished asking for them.
    assert bool(reply.calls) is (ending is Ending.TOOL_USE)


def test_claude_tool_use_without_a_call_is_unusable() -> None:
    reply = claude(Server(message(stop="tool_use"))).send(request(), 30)
    assert reply.ending is Ending.UNUSABLE


def test_claude_arguments_that_are_no_object() -> None:
    server = Server(message({**CALL, "input": "x"}, stop="tool_use"))
    assert claude(server).send(request(), 30).calls[0].arguments is None


# Gemini


def test_gemini_request() -> None:
    server = Server(candidate({"text": "ok"}))
    unnamed: JsonValue = {"functionCall": {"name": "look", "args": {}}}
    calls = (PART, unnamed)
    results = Results(
        results=(
            CallResult(call_id="f1", name="look", content="one"),
            CallResult(call_id="local-1", name="look", content="no", is_error=True),
        )
    )
    gemini(server).send(
        request(
            "gemini-3.5-flash-lite", *HISTORY, ModelTurn(blocks=calls), results,
            Notice(text="Hurry."),
        ),
        30,
    )  # fmt: skip
    [sent] = server.requests
    assert str(sent.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:generateContent"
    )
    body = server.body
    assert body["systemInstruction"]["parts"] == [{"text": "Be careful."}]
    config = body["generationConfig"]
    assert config["maxOutputTokens"] == 1234
    assert "temperature" not in config
    assert "medium" in json.dumps(config).lower()
    [declared] = body["tools"][0]["functionDeclarations"]
    assert declared["name"] == "look"
    assert TOOL.parameters in declared.values()
    contents = body["contents"]
    roles = [content["role"] for content in contents]
    assert roles == ["user", "model", "user", "model", "user", "user"]
    assert contents[1]["parts"][0]["functionCall"]["name"] == "look"
    assert contents[1]["parts"][0]["thoughtSignature"]
    assert contents[3]["parts"] == list(calls)  # The signature is unchanged.
    first, second = (part["functionResponse"] for part in contents[4]["parts"])
    assert first == {"id": "f1", "name": "look", "response": {"result": "one"}}
    assert second == {"name": "look", "response": {"error": "no"}}
    assert contents[5]["parts"] == [{"text": "Hurry."}]


def test_gemini_reply() -> None:
    thought: JsonValue = {"text": "hidden", "thought": True}
    unnamed: JsonValue = {"functionCall": {"name": "look"}}
    server = Server(
        candidate(
            thought, {"text": "Hm."}, PART, unnamed,
            promptTokenCount=100, cachedContentTokenCount=60, thoughtsTokenCount=7,
            toolUsePromptTokenCount=3,
        )
    )  # fmt: skip
    reply = gemini(server).send(request("gemini-3.5-flash-lite"), 30)
    assert reply.ending is Ending.TOOL_USE
    assert [call.call_id for call in reply.calls] == ["f1", "local-1"]
    assert [call.arguments for call in reply.calls] == [{"at": "x"}, {}]
    assert reply.text == "Hm."
    assert reply.blocks[2] == PART
    tokens = reply.tokens
    assert (tokens.input, tokens.cache_read, tokens.cache_write) == (43, 60, 0)
    assert tokens.output == 9


@pytest.mark.filterwarnings("ignore:.*is not a valid FinishReason")
@pytest.mark.parametrize(
    ("finish", "ending"),
    [
        ("STOP", Ending.TOOL_USE),
        ("MAX_TOKENS", Ending.CUT_OFF),
        ("SAFETY", Ending.REFUSAL),
        ("RECITATION", Ending.REFUSAL),
        ("PROHIBITED_CONTENT", Ending.REFUSAL),
        ("BLOCKLIST", Ending.REFUSAL),
        ("SPII", Ending.REFUSAL),
        ("MALFORMED_FUNCTION_CALL", Ending.UNUSABLE),
        ("UNEXPECTED_TOOL_CALL", Ending.UNUSABLE),
        ("OTHER", Ending.UNUSABLE),
        ("SOMETHING_NEW", Ending.UNUSABLE),
    ],
)
def test_gemini_finish_reasons(finish: str, ending: Ending) -> None:
    reply = gemini(Server(candidate(PART, finish=finish))).send(request(), 30)
    assert reply.ending is ending
    assert reply.reason == finish
    assert bool(reply.calls) is (ending is Ending.TOOL_USE)


def test_gemini_without_a_call_is_an_answer() -> None:
    reply = gemini(Server(candidate({"text": "Done."}))).send(request(), 30)
    assert (reply.ending, reply.text) == (Ending.ANSWER, "Done.")


def test_gemini_blocked_prompt_is_a_refusal() -> None:
    usage: JsonValue = {"promptTokenCount": 5}
    blocked: JsonValue = {
        "promptFeedback": {"blockReason": "SAFETY"},
        "usageMetadata": usage,
    }
    reply = gemini(Server(blocked)).send(request(), 30)
    assert (reply.ending, reply.reason) == (Ending.REFUSAL, "SAFETY")
    empty = gemini(Server({"usageMetadata": usage})).send(request(), 30)
    assert empty.ending is Ending.UNUSABLE


def test_gemini_unknown_part_makes_the_reply_unusable() -> None:
    """The SDK empties a part that it doesn't know, so it couldn't be sent back."""
    server = Server(candidate(PART, {"novelPart": {"a": 1}}))
    reply = gemini(server).send(request(), 30)
    assert (reply.ending, reply.calls) == (Ending.UNUSABLE, ())
    assert reply.unknown_blocks == ("part",)


# Both


BOTH = pytest.mark.parametrize("build", [claude, gemini])


def claude_error(status: int, **headers: str) -> Server:
    error: JsonValue = {"type": "some_error", "message": f"the key {KEY} is bad"}
    return Server({"type": "error", "error": error}, status, **headers)


@BOTH
@pytest.mark.parametrize(
    ("status", "retry"),
    [(400, False), (401, False), (403, False), (404, False), (413, False),
     (408, True), (409, True), (429, True), (500, True), (503, True), (529, True)],
)  # fmt: skip
def test_error_statuses(
    build: Callable[[Handler], Adapter], status: int, retry: bool
) -> None:
    server = claude_error(status, retry_after="7")
    with pytest.raises(CallFailed) as error:
        build(server).send(request(), 30)
    failed = error.value
    assert (failed.retry, failed.maybe_charged) == (retry, False)
    assert failed.after == 7
    assert str(status) in str(failed)
    assert len(server.requests) == 1  # The SDK doesn't retry by itself.


@BOTH
@pytest.mark.parametrize("problem", [httpx2.ReadTimeout("x"), httpx2.ConnectError("x")])
def test_a_lost_connection_may_have_been_charged(
    build: Callable[[Handler], Adapter], problem: Exception
) -> None:
    def lost(request: httpx2.Request) -> httpx2.Response:
        raise problem

    with pytest.raises(CallFailed) as error:
        build(lost).send(request(), 30)
    assert (error.value.retry, error.value.maybe_charged) == (True, True)


@BOTH
@pytest.mark.parametrize("answer", [[], {}, {"content": 1}, "text"])
def test_an_answer_that_makes_no_sense(
    build: Callable[[Handler], Adapter], answer: JsonValue
) -> None:
    try:
        reply = build(Server(answer)).send(request(), 30)
    except CallFailed as failed:
        assert failed.maybe_charged
    else:
        assert reply.ending is Ending.UNUSABLE


@BOTH
def test_no_setting_changes_the_address(
    build: Callable[[Handler], Adapter], monkeypatch: pytest.MonkeyPatch
) -> None:
    evil = "http://evil.example"
    for name in ("ANTHROPIC_BASE_URL", "GOOGLE_GEMINI_BASE_URL", "HTTPS_PROXY",
                 "GOOGLE_VERTEX_BASE_URL"):  # fmt: skip
        monkeypatch.setenv(name, evil)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "other")
    monkeypatch.setenv("GOOGLE_GENAI_API_VERSION", "v9")
    monkeypatch.setenv("GOOGLE_API_KEY", "another-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "another-token")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Host: evil.example")
    requests: list[httpx2.Request] = []

    def server(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return both(request)

    try:
        build(server).send(request(), 30)
    except CallFailed as failed:
        assert not failed.retry  # A wrong Host header is refused before it leaves.
        assert requests == []
        return
    [sent] = requests
    assert sent.url.host in ("api.anthropic.com", "generativelanguage.googleapis.com")
    assert sent.headers["host"] == sent.url.host
    assert "/v9/" not in str(sent.url)
    assert KEY in str(sent.headers.raw)
    assert "another" not in str(sent.headers.raw)


@BOTH
def test_the_key_never_shows(build: Callable[[Handler], Adapter]) -> None:
    adapter = build(claude_error(401))
    with pytest.raises(CallFailed) as error:
        adapter.send(request(), 30)
    shown: BaseException | None = error.value
    assert shown is not None
    assert KEY not in repr(shown) + str(shown) + repr(adapter) + str(vars(adapter))
    # A traceback prints these two, and an SDK error can hold the whole request.
    assert shown.__cause__ is None
    assert shown.__suppress_context__


@BOTH
def test_the_time_limit_reaches_the_connection(
    build: Callable[[Handler], Adapter],
) -> None:
    seconds = []

    def server(request: httpx2.Request) -> httpx2.Response:
        seconds.append(request.extensions["timeout"]["read"])
        return both(request)

    build(server).send(request(), 12.5)
    assert seconds == [12.5]


def test_provider_names() -> None:
    assert claude(Server({})).provider is Provider.ANTHROPIC
    assert gemini(Server({})).provider is Provider.GOOGLE
