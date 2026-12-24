"""The port that Cloud Run chooses."""

import os
import re


def read_port() -> int:
    """Read PORT, which Cloud Run sets."""
    value = os.environ.get("PORT", "8080")
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise SystemExit("PORT must be a number from 1 to 65535")
    return int(value)
