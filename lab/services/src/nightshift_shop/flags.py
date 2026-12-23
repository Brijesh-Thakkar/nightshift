"""Feature flags from a mounted JSON file, which is read again while running."""

import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from nightshift_shop.logs import ShopLog


class Flags(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    # Queue payments instead of calling the provider.
    payment_fallback: bool = False


class FlagStore:
    def __init__(self, path: Path | None, log: ShopLog) -> None:
        self.path = path
        self.log = log
        self.current = Flags()
        self._content: bytes | None = None
        self._first = True

    def refresh(self) -> None:
        """Read the file if it changed. An unusable file keeps the last values."""
        if self.path is None:
            return
        try:
            content = self.path.read_bytes()
        except OSError:
            content = b""
        if content == self._content:
            return
        self._content = content
        try:
            flags = Flags.model_validate_json(content)
        except ValidationError:
            self.log.error("flags_unreadable", "The feature flags could not be read.")
            return
        for name in Flags.model_fields:
            old, new = getattr(self.current, name), getattr(flags, name)
            if old != new and not self._first:
                self.log.info(
                    "flag_changed",
                    "A feature flag changed.",
                    flag=name,
                    old_value=old,
                    new_value=new,
                )
        self.current = flags
        self._first = False

    async def watch(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            self.refresh()
