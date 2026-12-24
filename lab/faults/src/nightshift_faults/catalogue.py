"""The 24 types of problem (PRD section 5.2): cause, targets, severity, fix and paths.

A severity is a number from 0 to 1. Each type turns it into its own unit, and both ends
of that range are meant to pass the impact gate (LAB-12). The label comes from here, and
never from what was measured (LAB-15).

An error of the catalog or the cart alone doesn't count against any objective, because a
customer can still order. So those two are targets only where they get slow.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial

from nightshift_core.actions import Action, ActionName
from nightshift_core.components import ComponentId
from nightshift_faults.operations import (
    BlockNames,
    ClosePath,
    CreateIndex,
    Damage,
    Delay,
    DropConnections,
    EndTransactions,
    ExpireCached,
    HoldRows,
    Migrate,
    MoveEvent,
    Operation,
    Release,
    Reset,
    Restore,
    RestoreNetwork,
    RotateCredentials,
    SendEvent,
    SetFlag,
    SetLimits,
    SetProvider,
    SetServicePort,
    SetStoreMemory,
    SetValues,
)

GATEWAY, CATALOG, CART, CHECKOUT = (
    ComponentId.GATEWAY, ComponentId.CATALOG, ComponentId.CART, ComponentId.CHECKOUT,
)  # fmt: skip
INVENTORY, PAYMENT, NOTIFIER = (
    ComponentId.INVENTORY, ComponentId.PAYMENT, ComponentId.NOTIFIER,
)  # fmt: skip
POSTGRES, REDIS, PROVIDER = (
    ComponentId.POSTGRES, ComponentId.REDIS, ComponentId.PAYMENT_PROVIDER,
)  # fmt: skip

SEARCH_INDEX = "products_search_idx"
FALLBACK = "payment_fallback"
RAMP = (0.25, 0.5, 0.75, 1.0)
# How a problem in each component reaches the customer. The notifier's ends there.
ROUTES: dict[ComponentId, tuple[tuple[ComponentId, ...], ...]] = {
    GATEWAY: ((GATEWAY,),),
    CATALOG: ((CATALOG, GATEWAY),),
    CART: ((CART, GATEWAY), (CART, CHECKOUT, GATEWAY)),
    CHECKOUT: ((CHECKOUT, GATEWAY),),
    INVENTORY: ((INVENTORY, CHECKOUT, GATEWAY),),
    PAYMENT: ((PAYMENT, CHECKOUT, GATEWAY),),
    PROVIDER: ((PROVIDER, PAYMENT, CHECKOUT, GATEWAY),),
    NOTIFIER: ((NOTIFIER,),),
}


class Need(StrEnum):
    """What must be so before the recording starts, for the problem to matter."""

    # The database is some milliseconds away, as in another data centre.
    DISTANCE = "distance"
    # The catalog still holds many old products, so an unindexed search is slow.
    HISTORY = "history"
    # Searching has no index, and nobody notices, because results are cached for long.
    HIDDEN_BY_CACHE = "hidden_by_cache"
    # The target replaces its pods without starting a new one first.
    SIMPLE_ROLLOUT = "simple_rollout"
    # Payment runs the version whose fallback doesn't work.
    UNTRIED_FALLBACK = "untried_fallback"


@dataclass(frozen=True)
class Cause:
    """One problem, ready to be caused.

    `levels` holds what to do at each step of a gradual onset. A sudden one has a single
    step. `accepted` lists every right answer, and the reference fix is the first one.
    """

    fault_id: str
    target: ComponentId
    severity: float
    levels: tuple[tuple[Operation, ...], ...]
    fix: tuple[Operation, ...]
    accepted: tuple[Action, ...]
    paths: tuple[tuple[ComponentId, ...], ...]
    needs: frozenset[Need] = frozenset()

    @property
    def involved(self) -> frozenset[ComponentId]:
        """Harmless changes and disturbances stay away from these."""
        named = {
            getattr(operation, name, None)
            for level in self.levels
            for operation in level
            for name in ("service", "caller", "callee")
        }
        reached = {component for path in self.paths for component in path}
        return frozenset(reached | {n for n in named if isinstance(n, ComponentId)})


type Build = Callable[[ComponentId, float, bool], Cause]


@dataclass(frozen=True)
class FaultType:
    fault_id: str
    summary: str
    targets: tuple[ComponentId, ...]
    build: Build = field(repr=False)
    gradual: bool = False
    held_out: bool = False

    def cause(self, target: ComponentId, severity: float, gradual: bool) -> Cause:
        if target not in self.targets:
            raise ValueError(f"{self.fault_id} can't happen at {target}")
        if not 0 <= severity <= 1:
            raise ValueError("a severity is a number from 0 to 1")
        if gradual and not self.gradual:
            raise ValueError(f"{self.fault_id} is always sudden")
        return self.build(target, severity, gradual)


def between(low: float, high: float, severity: float) -> float:
    """Return `low` for severity 0 and `high` for severity 1. `low` may be larger."""
    return low + (high - low) * severity


def whole(low: float, high: float, severity: float) -> int:
    return round(between(low, high, severity))


def _action(name: ActionName, **args: str | bool | float) -> Action:
    return Action(action=name, args=args)


ESCALATE = _action(ActionName.ESCALATE)


def _rollback(target: ComponentId) -> Action:
    return _action(ActionName.ROLLBACK_DEPLOYMENT, service=target.value)


def _revert(target: ComponentId) -> Action:
    return _action(ActionName.REVERT_CONFIG, object=target.value)


def _database_paths(*services: ComponentId) -> tuple[tuple[ComponentId, ...], ...]:
    return tuple((POSTGRES, *route) for name in services for route in ROUTES[name])


# Resources


def _low_cpu(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # The catalog does less for each request than the gateway, so it needs less.
    low, high = (90, 60) if target is GATEWAY else (45, 30)
    millicores = whole(low, high, severity)
    return Cause(
        "F01", target, severity,
        levels=((SetLimits(target, cpu=f"{millicores}m"),),),
        fix=(Restore(target),),
        accepted=(
            _rollback(target),
            _action(
                ActionName.RAISE_RESOURCE_LIMIT, service=target.value, resource="cpu"
            ),
        ),
        paths=ROUTES[target],
    )  # fmt: skip


def _growing_memory(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # About 90 MB are free, and there is about one request a second. After each restart
    # Kubernetes waits longer. A dead catalog would only give fast errors on searches,
    # and those count for no objective.
    kilobytes = whole(1600, 3200, severity)
    return Cause(
        "F02", target, severity,
        levels=((Release(target, "recent-requests", kilobytes * 1024 // 32),),),
        fix=(Restore(target),),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
    )  # fmt: skip


def _small_store(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F03", target, severity,
        levels=((SetStoreMemory(round(between(0.15, 0.05, severity), 2)),),),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=((REDIS, CATALOG, GATEWAY),),
        needs=frozenset({Need.HISTORY, Need.HIDDEN_BY_CACHE}),
    )  # fmt: skip


# The network. The callee is the target: seen from the caller, it looks slow or broken.


CALLERS = {
    CATALOG: GATEWAY, CART: GATEWAY, CHECKOUT: GATEWAY, INVENTORY: CHECKOUT,
    PAYMENT: CHECKOUT, POSTGRES: INVENTORY,
}  # fmt: skip


def _callee_paths(callee: ComponentId) -> tuple[tuple[ComponentId, ...], ...]:
    if callee is POSTGRES:
        return _database_paths(CALLERS[POSTGRES])
    return tuple(path for path in ROUTES[callee] if path[1] is CALLERS[callee])


def _slow_network(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # Each service waits for one second, checkout four for a payment, and a reservation
    # needs many round trips to the database.
    low, high = {
        PAYMENT: (4200, 6000), INVENTORY: (1050, 1800), POSTGRES: (150, 400),
    }.get(target, (550, 900))  # fmt: skip
    full = between(low, high, severity)
    steps = RAMP if gradual else (1.0,)
    return Cause(
        "F04", target, severity,
        levels=tuple(
            (Delay(CALLERS[target], target, round(full * step)),) for step in steps
        ),
        fix=(RestoreNetwork(target),),
        accepted=(ESCALATE,),
        paths=_callee_paths(target),
    )  # fmt: skip


def _resets(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # A reservation is tried three times, so more has to go wrong there.
    low, high = (0.4, 0.8) if target is INVENTORY else (0.08, 0.4)
    full = between(low, high, severity)
    steps = RAMP if gradual else (1.0,)
    return Cause(
        "F05", target, severity,
        levels=tuple(
            (Reset(CALLERS[target], target, round(full * step, 3)),) for step in steps
        ),
        fix=(RestoreNetwork(target),),
        accepted=(ESCALATE,),
        paths=_callee_paths(target),
    )  # fmt: skip


def _no_names(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F06", target, severity,
        levels=(
            (
                BlockNames(target, round(between(0.7, 1.0, severity), 2)),
                DropConnections(target, outgoing=True),
            ),
        ),
        fix=(RestoreNetwork(target),),
        accepted=(ESCALATE,),
        paths=ROUTES[target],
    )  # fmt: skip


def _closed_path(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F07", target, severity,
        levels=(
            (
                ClosePath(CALLERS[target], target),
                DropConnections(target, outgoing=False),
            ),
        ),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=_callee_paths(target),
    )  # fmt: skip


# Configuration


def _wrong_address(target: ComponentId, severity: float, gradual: bool) -> Cause:
    dependency, setting = {
        GATEWAY: (CHECKOUT, "SHOP_CHECKOUT_URL"),
        CHECKOUT: (INVENTORY, "SHOP_INVENTORY_URL"),
        PAYMENT: (PROVIDER, "SHOP_PROVIDER_URL"),
    }[target]
    # A name that is gone, or a closed port. A wrong service would answer "not found",
    # which counts as a correct answer to an order.
    gone, closed = f"http://{dependency}-v1:8080", f"http://{dependency}:8081"
    address = gone if severity < 1 / 2 else closed
    return Cause(
        "F08", target, severity,
        levels=((SetValues(target, {setting: address}),),),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
    )  # fmt: skip


def _bad_credentials(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F09", target, severity,
        levels=((RotateCredentials(target, valid=False),),),
        fix=(RotateCredentials(target, valid=True),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
    )  # fmt: skip


def _small_pool(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # One order in a second hardly ever meets another one at the pool. So the service's
    # own loop asks more often too, and the two share the single connection. With the
    # usual four connections the same wait and the same loop do no harm.
    wait = f"{round(between(0.03, 0.01, severity), 3)}"
    loop = {
        CHECKOUT: "SHOP_RELAY_INTERVAL_S",
        INVENTORY: "SHOP_EXPIRY_INTERVAL_S",
    }[target]
    values = {"SHOP_POOL_SIZE": "1", "SHOP_POOL_TIMEOUT_S": wait, loop: "0.02"}
    return Cause(
        "F10", target, severity,
        levels=((SetValues(target, values),),),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
        needs=frozenset({Need.DISTANCE}),
    )  # fmt: skip


def _short_timeout(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # The payment company needs 96 to 144 ms, and everything above it a little more.
    setting, low, high = {
        PAYMENT: ("SHOP_PROVIDER_TIMEOUT_S", 0.13, 0.1),
        CHECKOUT: ("SHOP_PAYMENT_TIMEOUT_S", 0.135, 0.105),
        GATEWAY: ("SHOP_CHECKOUT_TIMEOUT_S", 0.2, 0.15),
    }[target]
    seconds = round(between(low, high, severity), 3)
    return Cause(
        "F11", target, severity,
        levels=((SetValues(target, {setting: f"{seconds}"}),),),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
    )  # fmt: skip


def _untried_flag(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F12", target, severity,
        levels=((SetFlag(FALLBACK, True),),),
        fix=(SetFlag(FALLBACK, False),),
        accepted=(_action(ActionName.SET_FEATURE_FLAG, flag=FALLBACK, value=False),),
        paths=ROUTES[target],
        needs=frozenset({Need.UNTRIED_FALLBACK}),
    )  # fmt: skip


# Releases


def _release(
    fault_id: str,
    patches: dict[ComponentId, tuple[str, int, int]],
    target: ComponentId,
    severity: float,
    gradual: bool,
) -> Cause:
    patch, low, high = patches[target]
    needs = {Need.DISTANCE} if fault_id == "F14" else set()
    return Cause(
        fault_id, target, severity,
        levels=((Release(target, patch, whole(low, high, severity)),),),
        fix=(Restore(target),),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
        needs=frozenset(needs),
    )  # fmt: skip


BROKEN_PATHS = {
    CHECKOUT: ("note-label", 27, 18),
    INVENTORY: ("pack-sizes", 2, 1),
    PAYMENT: ("price-bands", 40_000, 15_000),
}
MANY_QUERIES = {CATALOG: ("fresh-prices", 18, 20)}


def _endless_retries(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # The small failure: requests to the catalog take 30 to 330 ms longer. The normal
    # version waits. This one gives up too early and closes the connection, so its next
    # attempt pays the delay twice, and only one in ten of those gets there in time.
    patience = whole(230, 190, severity)
    return Cause(
        "F15", target, severity,
        levels=(
            (Release(target, "keep-asking", patience),),
            (Delay(target, CATALOG, 180, spread=150),),
        ),
        fix=(Restore(target), RestoreNetwork(CATALOG)),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
    )  # fmt: skip


def _event_mismatch(target: ComponentId, severity: float, gradual: bool) -> Cause:
    patches = ("event-amount", "event-language", "event-count")
    patch = patches[min(2, int(severity * 3))]
    return Cause(
        "F16", target, severity,
        levels=((Release(target, patch),),),
        fix=(Restore(target),),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
    )  # fmt: skip


# Data


def _missing_index(target: ComponentId, severity: float, gradual: bool) -> Cause:
    statement = f"DROP INDEX catalog.{SEARCH_INDEX}"
    return Cause(
        "F17", target, severity,
        levels=((Migrate("0004_search_cleanup", statement),),),
        fix=(CreateIndex(SEARCH_INDEX),),
        accepted=(_action(ActionName.CREATE_APPROVED_INDEX, index_id=SEARCH_INDEX),),
        paths=_database_paths(CATALOG),
        needs=frozenset({Need.HISTORY}),
    )  # fmt: skip


def _held_rows(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F18", target, severity,
        levels=((HoldRows(round(between(0.2, 1.0, severity), 2)),),),
        fix=(EndTransactions(),),
        accepted=(_action(ActionName.END_LONG_TRANSACTIONS),),
        paths=_database_paths(INVENTORY),
    )  # fmt: skip


def _stuck_event(target: ComponentId, severity: float, gradual: bool) -> Cause:
    damage = tuple(Damage)[min(2, int(severity * 3))]
    return Cause(
        "F19", target, severity,
        levels=((SendEvent(damage),),),
        fix=(MoveEvent(),),
        accepted=(_action(ActionName.QUARANTINE_MESSAGE),),
        paths=ROUTES[target],
    )  # fmt: skip


def _short_cache(target: ComponentId, severity: float, gradual: bool) -> Cause:
    seconds = whole(3, 1, severity)
    values = {"SHOP_CACHE_TTL_S": f"{seconds}", "SHOP_CACHE_JITTER": "0"}
    return Cause(
        "F20", target, severity,
        levels=((SetValues(target, values), ExpireCached(45)),),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
        needs=frozenset({Need.HISTORY, Need.HIDDEN_BY_CACHE}),
    )  # fmt: skip


# Kubernetes


def _wrong_probe(target: ComponentId, severity: float, gradual: bool) -> Cause:
    path = ("/readyz", "/healthz", "/health/ready")[min(2, int(severity * 3))]
    return Cause(
        "F21", target, severity,
        levels=((Release(target, ready_path=path),),),
        fix=(Restore(target),),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
        needs=frozenset({Need.SIMPLE_ROLLOUT}),
    )  # fmt: skip


def _missing_image(target: ComponentId, severity: float, gradual: bool) -> Cause:
    return Cause(
        "F22", target, severity,
        levels=((Release(target, published=False),),),
        fix=(Restore(target),),
        accepted=(_rollback(target),),
        paths=ROUTES[target],
        needs=frozenset({Need.SIMPLE_ROLLOUT}),
    )  # fmt: skip


def _wrong_port(target: ComponentId, severity: float, gradual: bool) -> Cause:
    port = (8081, 8000, 80)[min(2, int(severity * 3))]
    return Cause(
        "F23", target, severity,
        levels=(
            (SetServicePort(target, port), DropConnections(target, outgoing=False)),
        ),
        fix=(Restore(target),),
        accepted=(_revert(target),),
        paths=ROUTES[target],
    )  # fmt: skip


# The payment company


def _provider(target: ComponentId, severity: float, gradual: bool) -> Cause:
    # Payment waits for three seconds. Answers spread by a fifth to each side, so the
    # lowest severity already loses a part of them.
    full = between(2800, 6000, severity)
    steps = RAMP if gradual else (1.0,)
    return Cause(
        "F24", target, severity,
        levels=tuple((SetProvider(round(full * step)),) for step in steps),
        fix=(SetFlag(FALLBACK, True),),
        accepted=(
            _action(ActionName.SET_FEATURE_FLAG, flag=FALLBACK, value=True),
            ESCALATE,
        ),
        paths=ROUTES[target],
    )  # fmt: skip


_TYPES = (
    FaultType("F01", "CPU limit set too low", (GATEWAY, CATALOG), _low_cpu),
    FaultType(
        "F02", "Memory grows until the container is killed",
        (CHECKOUT, INVENTORY, PAYMENT), _growing_memory,
    ),
    FaultType("F03", "Redis has too little memory", (REDIS,), _small_store),
    FaultType(
        "F04", "Added latency between two services",
        (CATALOG, CART, INVENTORY, PAYMENT, POSTGRES), _slow_network, gradual=True,
    ),
    FaultType(
        "F05", "Connection resets between two services",
        (CHECKOUT, PAYMENT, INVENTORY, POSTGRES), _resets, gradual=True,
    ),
    FaultType(
        "F06", "Name lookups fail for one service",
        (CHECKOUT, PAYMENT, INVENTORY), _no_names,
    ),
    FaultType(
        "F07", "A network policy blocks a needed path",
        (CHECKOUT, INVENTORY, PAYMENT, POSTGRES), _closed_path, held_out=True,
    ),
    FaultType(
        "F08", "Wrong address of another service",
        (GATEWAY, CHECKOUT, PAYMENT), _wrong_address,
    ),
    FaultType(
        "F09", "Invalid database password after a rotation",
        (CHECKOUT, INVENTORY), _bad_credentials,
    ),
    FaultType(
        "F10", "Database connection pool too small", (CHECKOUT,), _small_pool
    ),
    FaultType(
        "F11", "Timeout shorter than a normal answer",
        (GATEWAY, CHECKOUT, PAYMENT), _short_timeout,
    ),
    FaultType("F12", "A flag turns on a broken path", (PAYMENT,), _untried_flag),
    FaultType(
        "F13", "A new version fails on one path",
        tuple(BROKEN_PATHS), partial(_release, "F13", BROKEN_PATHS),
    ),
    FaultType(
        "F14", "A new version runs one query for each product",
        tuple(MANY_QUERIES), partial(_release, "F14", MANY_QUERIES),
    ),
    FaultType(
        "F15", "Endless retries make a small failure large", (GATEWAY,),
        _endless_retries,
    ),
    FaultType(
        "F16", "Producer and consumer disagree on a field", (NOTIFIER,),
        _event_mismatch, held_out=True,
    ),
    FaultType(
        "F17", "An index is missing after a migration", (POSTGRES,), _missing_index
    ),
    FaultType(
        "F18", "A long transaction holds locks", (POSTGRES,), _held_rows, held_out=True
    ),
    FaultType("F19", "One event blocks the consumer", (NOTIFIER,), _stuck_event),
    FaultType("F20", "Cached results expire too soon", (CATALOG,), _short_cache),
    FaultType(
        "F21", "The readiness probe has a wrong path",
        (CHECKOUT, INVENTORY, PAYMENT), _wrong_probe, held_out=True,
    ),
    FaultType(
        "F22", "The image tag doesn't exist",
        (NOTIFIER, CHECKOUT, INVENTORY, PAYMENT), _missing_image,
    ),
    FaultType(
        "F23", "A Service points at the wrong port",
        (CHECKOUT, INVENTORY, PAYMENT), _wrong_port,
    ),
    FaultType(
        "F24", "The payment company is slow or doesn't answer", (PROVIDER,), _provider,
        gradual=True,
    ),
)  # fmt: skip

TYPES = {item.fault_id: item for item in _TYPES}
