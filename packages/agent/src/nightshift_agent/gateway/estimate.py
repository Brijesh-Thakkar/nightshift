"""Estimate how long a prompt is, before it is sent.

No tokenizer is loaded, so the estimate is cautious. After the first call it builds on
what the provider measured, and only guesses the length of what was added since.
"""

import json

from nightshift_agent.gateway.messages import (
    HarnessCall,
    Message,
    ModelTurn,
    Notice,
    Request,
    Results,
    UserText,
)
from nightshift_core.model import StrictModel
from nightshift_telemetry.answer import estimate_tokens

MARGIN_PERCENT = 10
PER_PROMPT = 500  # The provider's own text around tools. Claude's is about 290.
PER_MESSAGE = 20


class Measured(StrictModel):
    """The first `messages` messages, the tools and the prompt took `tokens`."""

    messages: int
    tokens: int


def prompt_tokens(request: Request, measured: Measured | None) -> int:
    if measured is not None:
        return measured.tokens + _messages(request.messages[measured.messages :])
    fixed = estimate_tokens(request.system) + sum(
        estimate_tokens(tool.model_dump_json()) for tool in request.tools
    )
    return PER_PROMPT + _with_margin(fixed) + _messages(request.messages)


def _messages(messages: tuple[Message, ...]) -> int:
    return sum(
        PER_MESSAGE + _with_margin(estimate_tokens(_text(message)))
        for message in messages
    )


def _with_margin(tokens: int) -> int:
    return tokens + tokens * MARGIN_PERCENT // 100 + 1


def _text(message: Message) -> str:
    match message:
        case UserText() | Notice():
            return message.text
        case HarnessCall():
            return message.name
        case ModelTurn():
            return json.dumps(message.blocks)
        case Results():
            return message.model_dump_json()
