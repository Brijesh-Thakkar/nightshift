"""Claude, through Anthropic's official SDK.

The response is read from its JSON and not from the SDK's objects, so blocks go back
exactly as they arrived. PRD Appendix B lists the rules that this follows, and
docs/adr/0010-agent.md says which of them changed since.
"""

from typing import Any, cast

import anthropic
import httpx2
from pydantic import JsonValue

from nightshift_agent.gateway.adapter import (
    failed_status,
    lost_connection,
    refused_here,
    unreadable,
)
from nightshift_agent.gateway.messages import (
    CallResult,
    Ending,
    HarnessCall,
    Message,
    ModelTurn,
    Notice,
    Reply,
    Request,
    Results,
    Tokens,
    ToolCall,
    UserText,
)
from nightshift_agent.gateway.prices import Provider
from nightshift_agent.gateway.wire import WireError, http_client

HOST = "api.anthropic.com"
# Anything that isn't listed is unusable. `pause_turn` needs a server tool, and we have
# none. After `schema_enforcement_failed` no tool call may be run.
_ENDINGS = {
    "tool_use": Ending.TOOL_USE,
    "end_turn": Ending.ANSWER,
    "stop_sequence": Ending.ANSWER,
    "max_tokens": Ending.CUT_OFF,
    "model_context_window_exceeded": Ending.CUT_OFF,
    "refusal": Ending.REFUSAL,
}
_KNOWN_BLOCKS = {"text", "thinking", "redacted_thinking", "tool_use"}


class ClaudeAdapter:
    provider = Provider.ANTHROPIC

    def __init__(self, key: str, transport: httpx2.BaseTransport | None = None) -> None:
        self._client = anthropic.Anthropic(
            api_key=key,
            base_url=f"https://{HOST}",
            max_retries=0,  # The agent retries, because a retry needs budget too.
            http_client=http_client(HOST, transport),
        )

    def send(self, request: Request, seconds: float) -> Reply:
        try:
            raw = self._client.messages.with_raw_response.create(
                **_encode(request), timeout=seconds
            )
            body = raw.http_response.json()
        except anthropic.APIStatusError as error:
            details = error.body if isinstance(error.body, dict) else {}
            inner = details.get("error")
            kind = inner.get("type") if isinstance(inner, dict) else None
            headers = error.response.headers
            raise failed_status(error.status_code, kind, headers) from None
        except anthropic.APIConnectionError as error:
            if isinstance(error.__cause__, WireError):
                raise refused_here(error.__cause__) from None
            raise lost_connection() from None
        except anthropic.AnthropicError, httpx2.HTTPError, ValueError:
            raise unreadable() from None
        try:
            return _decode(body)
        except AttributeError, KeyError, TypeError, ValueError:
            raise unreadable() from None


def _encode(request: Request) -> dict[str, Any]:
    """Tools and the system prompt come first and never change, so they are cached."""
    return {
        "model": request.model,
        "max_tokens": request.max_output,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": request.effort.value},
        "cache_control": {"type": "ephemeral"},
        "system": [{"type": "text", "text": request.system}],
        "tools": [
            {
                "name": tool.name,
                "description": tool.description,
                "strict": True,
                "input_schema": tool.parameters,
            }
            for tool in request.tools
        ],
        "messages": [_message(message) for message in request.messages],
    }


def _message(message: Message) -> dict[str, Any]:
    match message:
        case UserText():
            return {"role": "user", "content": message.text}
        case HarnessCall():
            call = {
                "type": "tool_use",
                "id": message.call_id,
                "name": message.name,
                "input": {},
            }
            return {"role": "assistant", "content": [call]}
        case ModelTurn():
            return {"role": "assistant", "content": list(message.blocks)}
        case Results():
            return {"role": "user", "content": [_result(r) for r in message.results]}
        case Notice():
            return {"role": "system", "content": message.text}


def _result(result: CallResult) -> dict[str, Any]:
    block: dict[str, Any] = {
        "type": "tool_result",
        "tool_use_id": result.call_id,
        "content": result.content,
    }
    return {**block, "is_error": True} if result.is_error else block


def _decode(body: dict[str, Any]) -> Reply:
    blocks = cast("list[dict[str, JsonValue]]", body["content"])
    kinds = [str(block["type"])[:64] for block in blocks]
    calls = tuple(
        ToolCall(
            call_id=str(block["id"]),
            name=str(block["name"])[:100],
            arguments=block["input"] if isinstance(block["input"], dict) else None,
        )
        for block in blocks
        if block["type"] == "tool_use"
    )
    reason = str(body.get("stop_reason"))[:100]
    ending = _ENDINGS.get(reason, Ending.UNUSABLE)
    if ending is Ending.TOOL_USE and not calls:
        ending = Ending.UNUSABLE
    usage = body["usage"]
    return Reply(
        ending=ending,
        reason=reason,
        model=str(body.get("model"))[:200],
        text="".join(str(b["text"]) for b in blocks if b["type"] == "text"),
        calls=calls if ending is Ending.TOOL_USE else (),
        blocks=tuple(blocks),
        unknown_blocks=tuple(kind for kind in kinds if kind not in _KNOWN_BLOCKS),
        tokens=Tokens(
            input=usage["input_tokens"],
            cache_read=usage.get("cache_read_input_tokens") or 0,
            cache_write=usage.get("cache_creation_input_tokens") or 0,
            output=usage["output_tokens"],
        ),
    )
