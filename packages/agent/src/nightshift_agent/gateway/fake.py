"""A scripted model for tests. Nothing it says is ever a result."""

from collections.abc import Callable

from pydantic import JsonValue

from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.messages import Ending, Reply, Request, Tokens, ToolCall
from nightshift_agent.gateway.prices import Price, Provider

FAKE_MODEL = "fake-1"
FAKE_PRICE = Price(
    provider=Provider.FAKE,
    input_nano=100,
    cache_write_nano=125,
    cache_read_nano=10,
    output_nano=500,
    prompt_limit=100_000,
    source="Made up, for tests only.",
)

type Script = Callable[[Request], Reply | CallFailed]


class FakeAdapter:
    provider = Provider.FAKE

    def __init__(self, script: Script) -> None:
        self._script = script
        self.requests: list[Request] = []

    def send(self, request: Request, seconds: float) -> Reply:
        self.requests.append(request)
        found = self._script(request)
        if isinstance(found, CallFailed):
            raise found
        return found


def answer(
    text: str = "",
    *,
    ending: Ending = Ending.ANSWER,
    calls: tuple[ToolCall, ...] = (),
    input: int = 1000,
    output: int = 100,
    cache_read: int = 0,
) -> Reply:
    """Build a reply. Its blocks have the same shape as Claude's."""
    blocks: list[JsonValue] = [{"type": "thinking", "thinking": "", "signature": "s"}]
    if text:
        blocks.append({"type": "text", "text": text})
    for call in calls:
        block: dict[str, JsonValue] = {"type": "tool_use", "id": call.call_id}
        blocks.append({**block, "name": call.name, "input": call.arguments})
    return Reply(
        ending=Ending.TOOL_USE if calls else ending,
        reason="tool_use" if calls else "end",
        model=FAKE_MODEL,
        text=text,
        calls=calls,
        blocks=tuple(blocks),
        tokens=Tokens(input=input, cache_read=cache_read, cache_write=0, output=output),
    )
