"""Secrets are found by pattern and by entropy (PRD section 6.5, step 6)."""

import secrets
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nightshift_telemetry.redaction import REDACTED, has_secret, redact


# Written in two parts, so that the scanner of this repository doesn't match them.
@pytest.mark.parametrize(
    "secret",
    [
        "AKIA" + "IOSFODNN7EXAMPLE",
        "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",
        "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789",
        "github_pat_" + "11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz",
        "sk-ant-" + "api03-abcdefghijk",
        "xoxb-" + "1234567890-abcdef",
        "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
        "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
        "postgresql://shop:" + "hunter2@db/shop",
        "password=" + "hunter2",
        '"api_key": "' + 'abc123"',
        "Authorization: Bearer " + "abc.def",
    ],
)
def test_known_kinds_of_secrets_are_redacted(secret: str) -> None:
    text = redact(f"before {secret} after")
    assert REDACTED in text
    assert secret not in text
    assert text.startswith("before ")
    assert has_secret(secret)


@given(st.binary(min_size=32, max_size=64))
def test_long_random_hex_is_redacted(content: bytes) -> None:
    if len(set(content)) > 16:
        assert has_secret(f"key {content.hex()}00")


def test_random_text_is_redacted() -> None:
    for _ in range(200):
        assert has_secret(secrets.token_urlsafe(32))
    assert has_secret("ilEGsjtgkDZiEJeBqMSDRJHk_QCEVTbRICfyFdiuCXw"), "no digit"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Checkout success is below its objective.",
        "/api/carts/{cart_id}/items/{product_id}",
        "a" * 200,
        "a1" * 100,
        "reservations/confirmation/of/a/very/long/path/without/any/number",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        uuid.UUID(int=0x1234567890ABCDEF1234567890ABCDEF).hex,
        str(uuid.UUID(int=0x1234567890ABCDEF1234567890ABCDEF)),
    ],
)
def test_ordinary_text_is_kept(text: str) -> None:
    """32 hex digits are a trace ID or a UUID here, so entropy alone isn't enough."""
    assert redact(text) == text
    assert not has_secret(text)
