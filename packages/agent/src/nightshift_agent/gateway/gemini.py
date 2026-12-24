"""Gemini, through Google's official SDK and its generateContent method.

Google's newer Interactions API keeps conversations on its servers by default. This
method is stateless, so the whole conversation stays with us. Google calls it legacy
and still supports it. docs/adr/0010-agent.md has the reasons.
"""

import json
from typing import Any

import httpx2
from google import genai
from google.genai import errors, types
from pydantic import JsonValue

from nightshift_agent.gateway.adapter import (
    failed_status,
    lost_connection,
    refused_here,
    unreadable,
)
from nightshift_agent.gateway.messages import (
    Effort,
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

HOST = "generativelanguage.googleapis.com"
_LOCAL = "local-"  # Our own ID for a call to which the provider gave none.
# Google documents this value for a call that the model didn't make itself.
_NO_SIGNATURE = b"skip_thought_signature_validator"
_CUT_OFF = {"MAX_TOKENS", "CONTINUATION"}
_REFUSED = {
    "SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
    "ESCALATION", "MODEL_ARMOR", "PUP_LIMITED_DISABLED",
}  # fmt: skip
_LEVELS = {
    Effort.LOW: types.ThinkingLevel.LOW,
    Effort.MEDIUM: types.ThinkingLevel.MEDIUM,
    Effort.HIGH: types.ThinkingLevel.HIGH,
}


class GeminiAdapter:
    provider = Provider.GOOGLE

    def __init__(self, key: str, transport: httpx2.BaseTransport | None = None) -> None:
        self._client = genai.Client(
            vertexai=False,
            api_key=key,
            http_options=types.HttpOptions(
                base_url=f"https://{HOST}",
                api_version="v1beta",
                httpx_client=http_client(HOST, transport),
                # The agent retries, because a retry needs budget too.
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def send(self, request: Request, seconds: float) -> Reply:
        try:
            answer = self._client.models.generate_content(
                model=request.model,
                contents=[_content(message) for message in request.messages],
                config=_config(request, seconds),
            )
        except errors.APIError as error:
            headers = getattr(error.response, "headers", None)
            raise failed_status(error.code, error.status, headers) from None
        except WireError as error:
            raise refused_here(error) from None
        except httpx2.HTTPError:
            raise lost_connection() from None
        except AttributeError, KeyError, TypeError, ValueError:
            raise unreadable() from None
        try:
            return _decode(answer)
        except AttributeError, KeyError, TypeError, ValueError:
            raise unreadable() from None


def _config(request: Request, seconds: float) -> types.GenerateContentConfig:
    declared = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description,
            parameters_json_schema=tool.parameters,
        )
        for tool in request.tools
    ]
    return types.GenerateContentConfig(
        system_instruction=request.system,
        max_output_tokens=request.max_output,
        tools=[types.Tool(function_declarations=declared)],
        thinking_config=types.ThinkingConfig(thinking_level=_LEVELS[request.effort]),
        # The SDK must never run a tool by itself.
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        http_options=types.HttpOptions(timeout=max(1, int(seconds * 1000))),
    )


def _content(message: Message) -> types.Content:
    match message:
        case UserText() | Notice():
            return types.Content(role="user", parts=[types.Part(text=message.text)])
        case HarnessCall():
            call = types.FunctionCall(id=message.call_id, name=message.name, args={})
            part = types.Part(function_call=call, thought_signature=_NO_SIGNATURE)
            return types.Content(role="model", parts=[part])
        case ModelTurn():
            parts = [
                types.Part.model_validate_json(json.dumps(b)) for b in message.blocks
            ]
            return types.Content(role="model", parts=parts)
        case Results():
            responses = [
                types.FunctionResponse(
                    id=None if r.call_id.startswith(_LOCAL) else r.call_id,
                    name=r.name,
                    response={"error" if r.is_error else "result": r.content},
                )
                for r in message.results
            ]
            return types.Content(
                role="user",
                parts=[types.Part(function_response=r) for r in responses],
            )


def _decode(answer: types.GenerateContentResponse) -> Reply:
    candidate = answer.candidates[0] if answer.candidates else None
    content = candidate.content if candidate else None
    parts = (content.parts if content else None) or []
    blocks: list[JsonValue] = [
        part.model_dump(mode="json", exclude_none=True, by_alias=True) for part in parts
    ]
    unknown = tuple("part" for block in blocks if not block)
    calls = tuple(
        ToolCall(
            call_id=part.function_call.id or f"{_LOCAL}{index}",
            name=str(part.function_call.name)[:100],
            arguments=part.function_call.args or {},
        )
        for index, part in enumerate(p for p in parts if p.function_call)
        if part.function_call
    )
    ending, reason = _ending(answer, candidate, bool(calls))
    if unknown:
        ending = Ending.UNUSABLE
    return Reply(
        ending=ending,
        reason=reason[:100],
        model=str(answer.model_version)[:200],
        text="".join(part.text for part in parts if part.text and not part.thought),
        calls=calls if ending is Ending.TOOL_USE else (),
        blocks=tuple(blocks),
        unknown_blocks=unknown,
        tokens=_tokens(answer.usage_metadata),
    )


def _ending(
    answer: types.GenerateContentResponse,
    candidate: types.Candidate | None,
    has_calls: bool,
) -> tuple[Ending, str]:
    feedback = answer.prompt_feedback
    if feedback is not None and feedback.block_reason is not None:
        return Ending.REFUSAL, feedback.block_reason.value
    if candidate is None or candidate.finish_reason is None:
        return Ending.UNUSABLE, "None"
    reason = candidate.finish_reason.value
    if reason == "STOP":
        return (Ending.TOOL_USE if has_calls else Ending.ANSWER), reason
    if reason in _CUT_OFF:
        return Ending.CUT_OFF, reason
    return (Ending.REFUSAL if reason in _REFUSED else Ending.UNUSABLE), reason


def _tokens(usage: Any) -> Tokens:  # noqa: ANN401  (one of several SDK types)
    if usage is None:
        raise ValueError("the answer doesn't say what it used")
    cached = usage.cached_content_token_count or 0
    prompt = usage.prompt_token_count or 0
    return Tokens(
        input=max(0, prompt - cached) + (usage.tool_use_prompt_token_count or 0),
        cache_read=cached,
        cache_write=0,
        output=(usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0),
    )
