"""Versions of the shop with one mistake each, as small patches to its source.

The lab builds a real image from each. `{amount}` in a patch sets how much it hurts, and
the catalogue explains it. No patch may add a log message, because the agent knows the
list of messages. tests/test_fault_releases.py checks that.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from nightshift_core.components import ComponentId


class PatchError(RuntimeError):
    """The shop's source changed, so the patch has to be written again."""


@dataclass(frozen=True)
class Edit:
    """Replace a text that appears exactly once in a file of the package."""

    file: str
    old: str
    new: str


@dataclass(frozen=True)
class Patch:
    service: ComponentId | None  # None fits every service.
    edits: tuple[Edit, ...]

    def apply(self, package: Path, amount: int) -> None:
        for edit in self.edits:
            path = package / edit.file
            text = path.read_text(encoding="utf-8")
            if text.count(edit.old) != 1:
                raise PatchError(f"{edit.file} doesn't have the expected text once")
            new = edit.new.replace("{amount}", str(amount))
            path.write_text(text.replace(edit.old, new), encoding="utf-8")


def _edits(*edits: Iterable[str]) -> tuple[Edit, ...]:
    return tuple(Edit(*edit) for edit in edits)


PATCHES = {
    # Every answered request stays in memory, with `amount` times its 32 letters.
    "recent-requests": Patch(
        None,
        _edits(
            (
                "web.py",
                "        self.runtime = runtime\n\n"
                "    async def __call__(self, scope: Scope, receive: Receive, "
                "send: Send) -> None:\n"
                '        if scope["type"] != "http":\n',
                "        self.runtime = runtime\n"
                "        self.recent: dict[str, bytes] = {}\n\n"
                "    async def __call__(self, scope: Scope, receive: Receive, "
                "send: Send) -> None:\n"
                '        if scope["type"] != "http":\n',
            ),
            (
                "web.py",
                "            body = await self.read_body(scope, receive)\n",
                "            body = await self.read_body(scope, receive)\n"
                "            self.recent[request_id] = body + "
                "request_id.encode() * {amount}\n",
            ),
        ),
    ),
    # Only the code behind the flag is wrong, so nobody notices until it is turned on.
    "queue-mark": Patch(
        ComponentId.PAYMENT,
        _edits(
            (
                "services/payment.py",
                'mark = f"payments.queued:{request.order_id}"',
                'mark = f"payments.queued:{request.payment_id}"',
            )
        ),
    ),
    # The label has room for `amount` letters. A longer delivery note doesn't fit.
    "note-label": Patch(
        ComponentId.CHECKOUT,
        _edits(
            (
                "services/checkout.py",
                "        row = await self.claim(key, request)\n",
                '        label = [" "] * {amount}\n'
                '        for place, letter in enumerate(request.delivery_note or ""):\n'
                "            label[place] = letter\n"
                "        row = await self.claim(key, request)\n",
            )
        ),
    ),
    # Knows packs of up to `amount` pieces only.
    "pack-sizes": Patch(
        ComponentId.INVENTORY,
        _edits(
            (
                "services/inventory.py",
                "        wanted = {item.product_id: item.quantity for item in items}\n",
                "        packs = tuple(range({amount} + 1))\n"
                "        wanted = {item.product_id: packs[item.quantity] "
                "for item in items}\n",
            )
        ),
    ),
    # Has a price band for payments below two times `amount` only.
    "price-bands": Patch(
        ComponentId.PAYMENT,
        _edits(
            (
                "services/payment.py",
                "        if self.runtime.flags.current.payment_fallback:\n",
                '        band = ("small", "large")[request.amount_minor // {amount}]\n'
                "        assert band\n"
                "        if self.runtime.flags.current.payment_fallback:\n",
            )
        ),
    ),
    # Reads the first `amount` products of each page again, one by one.
    "fresh-prices": Patch(
        ComponentId.CATALOG,
        _edits(
            (
                "services/catalog.py",
                '        self.runtime.log.info(\n            "search_performed",\n',
                "        fresh = []\n"
                "        for item in page.items[:{amount}]:\n"
                "            async with self.database.transaction() as connection:\n"
                "                cursor = await connection.execute(\n"
                '                    f"{LIST} WHERE product_id = %s", '
                "(item.product_id,)\n"
                "                )\n"
                "                fresh += await cursor.fetchall()\n"
                "        page = ProductPage(\n"
                "            items=[Product.model_validate(row) for row in fresh]\n"
                "            + page.items[{amount}:]\n"
                "        )\n"
                "        self.runtime.log.info(\n"
                '            "search_performed",\n',
            )
        ),
    ),
    # Waits `amount` ms for an answer, and then asks again, at once and without end.
    "keep-asking": Patch(
        ComponentId.GATEWAY,
        _edits(
            (
                "upstream.py",
                "        for attempt in range(1, attempts + 1):\n",
                "        attempt = 0\n        while True:\n            attempt += 1\n",
            ),
            (
                "upstream.py",
                "                async with asyncio.timeout(self.timeout):\n",
                "                limit = {amount} / 1000 if attempts > 1 "
                "else self.timeout\n"
                "                async with asyncio.timeout(limit):\n",
            ),
            (
                "upstream.py",
                "            if attempt == attempts:\n",
                "            if attempts == 1:\n",
            ),
            (
                "upstream.py",
                "            await asyncio.sleep("
                "backoff(attempt, RETRY_BASE_S, RETRY_CAP_S))\n"
                '        raise AssertionError("unreachable")\n',
                "",
            ),
        ),
    ),
    # Each of these three expects an event that checkout doesn't send.
    "event-amount": Patch(
        ComponentId.NOTIFIER,
        _edits(
            (
                "schemas.py",
                "    item_count: int\n    total_minor: int\n",
                "    item_count: int\n    amount_minor: int\n",
            )
        ),
    ),
    "event-language": Patch(
        ComponentId.NOTIFIER,
        _edits(
            (
                "schemas.py",
                "    item_count: int\n    total_minor: int\n",
                "    item_count: int\n    language: str\n    total_minor: int\n",
            )
        ),
    ),
    "event-count": Patch(
        ComponentId.NOTIFIER,
        _edits(
            (
                "schemas.py",
                "    item_count: int\n    total_minor: int\n",
                "    item_count: str\n    total_minor: int\n",
            )
        ),
    ),
}
