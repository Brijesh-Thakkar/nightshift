"""What each provider's adapter must do, and how a failed call is described."""

import re
from collections.abc import Mapping
from typing import Protocol

from nightshift_agent.gateway.messages import Reply, Request
from nightshift_agent.gateway.prices import Provider

RETRIED = frozenset({408, 409, 429})  # And every status from 500 up.
_KIND = re.compile(r"[A-Za-z_]{1,64}")


class CallFailed(Exception):
    """A call without a usable answer.

    The text holds a status and a kind of error only. A provider's own message can
    repeat the request, so it is never kept. Raise it `from None` for the same reason.
    """

    def __init__(
        self,
        problem: str,
        *,
        retry: bool,
        maybe_charged: bool,
        after: float | None = None,
    ) -> None:
        super().__init__(problem)
        self.retry = retry
        self.maybe_charged = maybe_charged
        self.after = after  # Seconds that the provider asked us to wait.


class Adapter(Protocol):
    @property
    def provider(self) -> Provider: ...

    def send(self, request: Request, seconds: float) -> Reply:
        """Make one call, without a retry. Raises CallFailed."""
        ...


def failed_status(
    status: int, kind: object, headers: Mapping[str, str] | None
) -> CallFailed:
    """An error status comes instead of an answer, so nothing was charged."""
    name = kind if isinstance(kind, str) and _KIND.fullmatch(kind) else "error"
    try:
        after = float((headers or {}).get("retry-after", ""))
    except ValueError:
        after = None
    return CallFailed(
        f"HTTP {status} {name}",
        retry=status in RETRIED or status >= 500,
        maybe_charged=False,
        after=after,
    )


def lost_connection() -> CallFailed:
    return CallFailed("the connection was lost", retry=True, maybe_charged=True)


def refused_here(problem: Exception) -> CallFailed:
    return CallFailed(str(problem), retry=False, maybe_charged=False)


def unreadable() -> CallFailed:
    return CallFailed("the answer makes no sense", retry=True, maybe_charged=True)
