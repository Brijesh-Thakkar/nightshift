"""Waits between attempts. They grow, and they are random so clients spread out."""

from random import SystemRandom

RANDOM = SystemRandom()


def backoff(attempt: int, base: float, cap: float) -> float:
    """Return a random wait in seconds after failed attempt number 1, 2, 3 and so on."""
    return RANDOM.uniform(0, min(cap, base * 2 ** min(attempt - 1, 30)))
