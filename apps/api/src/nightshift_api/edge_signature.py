"""The signature that the edge Worker puts on each request (SEC-05).

docs/edge-signature.md defines it. Change that page and the shared examples first.
"""

import hashlib
import hmac
import re
from collections.abc import Sequence
from enum import StrEnum

TIMESTAMP_HEADER = b"x-edge-timestamp"
SIGNATURE_HEADER = b"x-edge-signature"
WINDOW_S = 60
MAX_BODY_BYTES = 64 * 1024


class Reason(StrEnum):
    """Why a request was refused. For the log only, never for the caller."""

    MISSING_HEADER = "missing_header"
    DUPLICATE_HEADER = "duplicate_header"
    MALFORMED_HEADER = "malformed_header"
    EXPIRED = "expired"
    FROM_THE_FUTURE = "from_the_future"
    BODY_TOO_LARGE = "body_too_large"
    BODY_INCOMPLETE = "body_incomplete"
    WRONG_SIGNATURE = "wrong_signature"


class RefusedError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason = reason


def sign(key: bytes, timestamp: bytes, method: str, target: bytes, body: bytes) -> str:
    """Sign a request. The target is the raw path and query from the wire."""
    body_hash = hashlib.sha256(body).hexdigest()
    message = b"\n".join(
        [b"v1", timestamp, method.encode(), target, body_hash.encode()]
    )
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def read_headers(headers: Sequence[tuple[bytes, bytes]]) -> tuple[bytes, bytes]:
    """Return the timestamp and signature, each present once and well formed."""
    timestamp = single(headers, TIMESTAMP_HEADER, rb"[1-9][0-9]{0,11}")
    signature = single(headers, SIGNATURE_HEADER, rb"[0-9a-f]{64}")
    return timestamp, signature


def single(
    headers: Sequence[tuple[bytes, bytes]], name: bytes, pattern: bytes
) -> bytes:
    values = [value for key, value in headers if key == name]
    if not values:
        raise RefusedError(Reason.MISSING_HEADER)
    if len(values) > 1:
        raise RefusedError(Reason.DUPLICATE_HEADER)
    if not re.fullmatch(pattern, values[0]):
        raise RefusedError(Reason.MALFORMED_HEADER)
    return values[0]


def check_time(timestamp: bytes, now: float) -> None:
    age = now - int(timestamp)
    if age > WINDOW_S:
        raise RefusedError(Reason.EXPIRED)
    if age < -WINDOW_S:
        raise RefusedError(Reason.FROM_THE_FUTURE)


def check_signature(
    keys: Sequence[bytes],
    signature: bytes,
    timestamp: bytes,
    method: str,
    target: bytes,
    body: bytes,
) -> None:
    # Every key is compared in constant time, and none is skipped after a match.
    matches = [
        hmac.compare_digest(
            sign(key, timestamp, method, target, body).encode(), signature
        )
        for key in keys
    ]
    if not any(matches):
        raise RefusedError(Reason.WRONG_SIGNATURE)
