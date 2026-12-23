"""Find secrets by pattern and by entropy (PRD section 6.5, step 6).

The recorder will use this when it writes a bundle, and the sanitizer when it reads one.
Exactly 32 hex digits are left alone, because trace IDs and UUIDs look like that.
"""

import math
import re
from collections import Counter

REDACTED = "[REDACTED]"
# Bits per character. Hex digits hold at most 4 each. Long names without any digit, such
# as paths, reach about 4, so they need more to look random.
MIN_BITS = 3.5
MIN_BITS_HEX = 3.0
MIN_BITS_LETTERS = 4.3

_PATTERNS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\bgh[opsur]_[0-9A-Za-z]{20,}"
    r"|\bgithub_pat_[0-9A-Za-z_]{20,}"
    r"|\bsk-[0-9A-Za-z_-]{10,}"
    r"|\bxox[a-z]-[0-9A-Za-z-]{10,}"
    r"|\beyJ[0-9A-Za-z_-]{5,}\.[0-9A-Za-z_-]+\.[0-9A-Za-z_-]*"
    r"|(?<=://)[^\s/@:]*:[^\s/@]+(?=@)"
    r"|\b(?:bearer|basic)\s+[0-9A-Za-z._~+/=-]{6,}"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key)[\"']?\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE | re.DOTALL,
)
_LONG_WORD = re.compile(r"[0-9A-Za-z+/_=-]{24,}")
_HEX = re.compile(r"[0-9a-fA-F]+")
_ID = re.compile(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def redact(text: str) -> str:
    """Replace every secret in a text, and keep the rest."""
    return _LONG_WORD.sub(_redact_if_random, _PATTERNS.sub(REDACTED, text))


def has_secret(text: str) -> bool:
    return redact(text) != text


def _redact_if_random(match: re.Match[str]) -> str:
    word = match.group()
    if _ID.fullmatch(word):
        return word
    if _HEX.fullmatch(word):
        limit = MIN_BITS_HEX
    elif any(character.isdigit() for character in word):
        limit = MIN_BITS
    else:
        limit = MIN_BITS_LETTERS
    return REDACTED if _entropy(word) >= limit else word


def _entropy(word: str) -> float:
    """Return the bits per character, from how often each character appears."""
    shares = [count / len(word) for count in Counter(word).values()]
    return -sum(share * math.log2(share) for share in shares)
