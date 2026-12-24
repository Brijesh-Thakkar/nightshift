"""Choose the model from the environment (PRD section 6.7).

- NIGHTSHIFT_LLM_MODEL: a model from prices.toml. It decides the provider too.
- NIGHTSHIFT_LLM_EFFORT: low, medium or high.
- ANTHROPIC_API_KEY or GEMINI_API_KEY: only the key of the chosen provider is read.
"""

from collections.abc import Mapping
from pathlib import Path

import httpx2

from nightshift_agent.gateway.claude import ClaudeAdapter
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.gemini import GeminiAdapter
from nightshift_agent.gateway.messages import Effort
from nightshift_agent.gateway.prices import Provider, UnknownModel, price_of
from nightshift_agent.gateway.wire import Recorder, Replayer

DEFAULT_MODEL = "gemini-3.5-flash-lite"  # Free on Google's free tier.
MODEL = "NIGHTSHIFT_LLM_MODEL"
EFFORT = "NIGHTSHIFT_LLM_EFFORT"
KEYS = {Provider.ANTHROPIC: "ANTHROPIC_API_KEY", Provider.GOOGLE: "GEMINI_API_KEY"}


class GatewayError(Exception):
    """The environment doesn't say how to reach a model. The text never has a key."""


def connect(
    environment: Mapping[str, str],
    *,
    record: Path | None = None,
    replay: Path | None = None,
    network: httpx2.BaseTransport | None = None,
) -> Gateway:
    """`record` adds every exchange to a file. `replay` reads one, without a key."""
    model = environment.get(MODEL) or DEFAULT_MODEL
    try:
        provider = price_of(model).provider
    except UnknownModel as error:
        raise GatewayError(f"{MODEL}: {error}") from None
    try:
        effort = Effort(environment.get(EFFORT) or Effort.MEDIUM)
    except ValueError:
        raise GatewayError(f"{EFFORT} must be low, medium or high") from None
    if replay is not None:
        key, network = "replayed", Replayer(replay)
    else:
        key = environment.get(KEYS[provider], "").strip()
        if not key:
            raise GatewayError(
                f"{KEYS[provider]} isn't set, and {model} can't be used without it"
            )
    if record is not None:
        inner = network or httpx2.HTTPTransport(trust_env=False, retries=0)
        network = Recorder(record, inner, key)
    if provider is Provider.GOOGLE:
        return Gateway(GeminiAdapter(key, network), model, effort)
    return Gateway(ClaudeAdapter(key, network), model, effort)
