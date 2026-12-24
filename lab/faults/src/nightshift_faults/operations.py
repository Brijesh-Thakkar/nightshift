"""What can be done to the running shop, as data.

A type of problem is a list of these. The stage in lab/faults/stage.py carries them out,
on the cluster or on local processes. The ones that subclass `Recorded` go through the
change tool, so they appear in the change log. The others leave no object, event or
change behind, because in reality nobody would have made them on purpose.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from nightshift_core.components import ComponentId


@dataclass(frozen=True)
class Operation:
    """One thing to do."""


@dataclass(frozen=True)
class Recorded(Operation):
    """A change that somebody made, with the role of who made it."""

    role: str = field(default="operator", kw_only=True)


@dataclass(frozen=True)
class SetValues(Recorded):
    """Set variables of a service, such as SHOP_POOL_SIZE."""

    service: ComponentId
    values: Mapping[str, str]


@dataclass(frozen=True)
class SetLimits(Recorded):
    service: ComponentId
    cpu: str | None = None
    memory: str | None = None


@dataclass(frozen=True)
class Scale(Recorded):
    service: ComponentId
    replicas: int


@dataclass(frozen=True)
class SetFlag(Recorded):
    flag: str
    value: bool


@dataclass(frozen=True)
class SetServicePort(Recorded):
    """Point a Service at another port of its pods."""

    service: ComponentId
    port: int


@dataclass(frozen=True)
class ClosePath(Recorded):
    """Take one caller out of the callee's network policy."""

    caller: ComponentId
    callee: ComponentId


@dataclass(frozen=True)
class SetStoreMemory(Recorded):
    """Give Redis room for only this share of the data that it holds now."""

    share: float


@dataclass(frozen=True)
class RotateCredentials(Recorded):
    """Give a service another database password. Only `valid` ones work."""

    service: ComponentId
    valid: bool


@dataclass(frozen=True)
class Migrate(Recorded):
    """Run a statement as the owner of the shop's tables."""

    name: str
    statement: str


@dataclass(frozen=True)
class Release(Recorded):
    """Deploy another version. `patch` names one from releases.py.

    Without a patch, it is the same code with another version number.
    """

    service: ComponentId
    patch: str | None = None
    amount: int = 0
    published: bool = True
    ready_path: str | None = None
    role: str = field(default="ci", kw_only=True)


@dataclass(frozen=True)
class Restore(Recorded):
    """Put back everything that was changed on this component since the start."""

    target: ComponentId


@dataclass(frozen=True)
class Delay(Operation):
    """Slow down what goes to the callee, from one caller or from everybody."""

    caller: ComponentId | None
    callee: ComponentId
    milliseconds: int
    spread: int = 0  # How much it differs from packet to packet, to both sides.


@dataclass(frozen=True)
class ExpireCached(Operation):
    """Let what the catalog cached long ago run out, spread over the next seconds.

    A lifetime counts from the moment an entry is stored. So another setting changes
    nothing for the entries that are there, and a recording can't wait for them.
    """

    seconds: int


@dataclass(frozen=True)
class Reset(Operation):
    """Reset a share of the connections between two components."""

    caller: ComponentId
    callee: ComponentId
    share: float


@dataclass(frozen=True)
class BlockNames(Operation):
    """Let a share of the name lookups of one service go unanswered."""

    service: ComponentId
    share: float


@dataclass(frozen=True)
class DropConnections(Operation):
    """End the open connections once. Without this, a kept one hides the problem."""

    service: ComponentId
    outgoing: bool


@dataclass(frozen=True)
class RestoreNetwork(Operation):
    """Undo everything that was done to one component's connections."""

    service: ComponentId


@dataclass(frozen=True)
class SetProvider(Operation):
    """How the external payment company behaves. None means as usual."""

    response_ms: int | None


@dataclass(frozen=True)
class HoldRows(Operation):
    """Change a share of the stock in a transaction that never ends."""

    share: float


@dataclass(frozen=True)
class EndTransactions(Operation):
    """End the transactions of the shop's roles that are older than a minute."""


class Damage(StrEnum):
    CUT = "cut"
    MISSING = "missing"
    WRONG_TYPE = "wrong_type"


@dataclass(frozen=True)
class SendEvent(Operation):
    """Add an order event that the notifier can't read."""

    damage: Damage


@dataclass(frozen=True)
class MoveEvent(Operation):
    """Move the event that the notifier is stuck on to another stream."""


@dataclass(frozen=True)
class CreateIndex(Operation):
    index: str


@dataclass(frozen=True)
class SetLoad(Operation):
    """Multiply the number of customers."""

    factor: int
