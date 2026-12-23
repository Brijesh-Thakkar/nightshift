"""Read prices.toml. Money is counted in whole billionths of a dollar ("nano")."""

import tomllib
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from importlib.resources import files
from typing import Annotated, Any

from pydantic import Field

from nightshift_agent.gateway.messages import Tokens
from nightshift_core.model import StrictModel

NANO = 1_000_000_000
_RATES = ("input", "cache_write", "cache_read", "output")

type Rate = Annotated[int, Field(ge=0)]


class UnknownModel(Exception):
    """The model has no price, so its cost couldn't be limited."""


class Provider(StrEnum):
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    FAKE = "fake"  # Scripted, for tests. It has no entry in prices.toml.


class Price(StrictModel):
    """Billionths of a dollar for one token."""

    provider: Provider
    input_nano: Rate
    cache_write_nano: Rate
    cache_read_nano: Rate
    output_nano: Rate
    prompt_limit: Annotated[int, Field(gt=0)]
    source: str

    def cost(self, tokens: Tokens) -> int:
        return (
            tokens.input * self.input_nano
            + tokens.cache_write * self.cache_write_nano
            + tokens.cache_read * self.cache_read_nano
            + tokens.output * self.output_nano
        )

    def worst_case(self, prompt: int, output: int) -> int:
        dearest = max(self.input_nano, self.cache_write_nano, self.cache_read_nano)
        return prompt * dearest + output * self.output_nano


def parse_prices(text: str) -> dict[str, Price]:
    return {
        name: _price(entry) for name, entry in tomllib.loads(text)["models"].items()
    }


def _price(entry: dict[str, Any]) -> Price:
    rates = {f"{name}_nano": _nano(str(entry[name])) for name in _RATES}
    return Price(
        provider=Provider(entry["provider"]),
        prompt_limit=entry["prompt_limit"],
        source=entry["source"],
        **rates,
    )


def _nano(usd_per_million: str) -> int:
    try:
        nano = Decimal(usd_per_million) * NANO / 1_000_000
    except InvalidOperation:
        raise ValueError("a price must be a number") from None
    if nano != nano.to_integral_value():
        raise ValueError("a price is too fine to count in whole billionths")
    return int(nano)


_TEXT = files("nightshift_agent.gateway").joinpath("prices.toml").read_text("utf-8")
CHECKED = tomllib.loads(_TEXT)["checked"]
PRICES = parse_prices(_TEXT)


def price_of(model: str) -> Price:
    if model not in PRICES:
        raise UnknownModel(
            f"there is no price for this model. Known: {', '.join(PRICES)}"
        )
    return PRICES[model]
