"""Every model has a dated price with a source, or it can't be started."""

import pytest

from nightshift_agent.gateway.prices import (
    CHECKED,
    PRICES,
    Provider,
    UnknownModel,
    parse_prices,
    price_of,
)


def test_the_models_of_the_prd_have_prices() -> None:
    haiku = price_of("claude-haiku-5-5")
    assert (haiku.input_nano, haiku.cache_write_nano) == (100, 125)
    assert (haiku.cache_read_nano, haiku.output_nano) == (10, 500)
    assert haiku.prompt_limit == 100_000
    assert price_of("claude-opus-5-6").output_nano == 20_000
    for name in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"):
        assert price_of(name).provider is Provider.GOOGLE


def test_every_price_says_where_it_comes_from() -> None:
    assert CHECKED.isoformat() >= "2026-12-24"
    for price in PRICES.values():
        assert price.source.startswith(
            ("https://platform.claude.com/", "https://aistudio.google.com/")
        )
        # The worst case of a prompt is reserved at the price of a cache write.
        assert price.cache_read_nano <= price.input_nano <= price.cache_write_nano


@pytest.mark.parametrize("model", ["claude-haiku-5-5-20261007", "", "fake-1"])
def test_a_model_without_a_price_is_refused(model: str) -> None:
    with pytest.raises(UnknownModel, match="no price"):
        price_of(model)


@pytest.mark.parametrize("amount", ["0.00005", "-1", "x"])
def test_a_price_that_cannot_be_counted_exactly_is_refused(amount: str) -> None:
    text = f"""
    checked = 2026-12-24
    [models.a]
    provider = "google"
    input = "{amount}"
    cache_write = "1"
    cache_read = "1"
    output = "1"
    prompt_limit = 1
    source = "https://aistudio.google.com/"
    """
    with pytest.raises(ValueError, match=r"price|input"):
        parse_prices(text)
