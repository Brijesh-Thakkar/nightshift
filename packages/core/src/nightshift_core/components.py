"""The one list of components that telemetry, labels and answers may name."""

from enum import StrEnum


class ComponentId(StrEnum):
    GATEWAY = "gateway"
    CATALOG = "catalog"
    CART = "cart"
    CHECKOUT = "checkout"
    INVENTORY = "inventory"
    PAYMENT = "payment"
    NOTIFIER = "notifier"
    POSTGRES = "postgres"
    REDIS = "redis"
    PAYMENT_PROVIDER = "payment-provider"


class ComponentKind(StrEnum):
    """What an answer says is broken. A service can fail because of its config."""

    SERVICE = "service"
    DATABASE = "database"
    CACHE = "cache"
    QUEUE = "queue"
    NETWORK = "network"
    CONFIG = "config"
    EXTERNAL = "external"


# What each component is. Every other component is a service from PRD section 5.1.
_DEPENDENCY_KINDS = {
    ComponentId.POSTGRES: ComponentKind.DATABASE,
    ComponentId.REDIS: ComponentKind.CACHE,
    ComponentId.PAYMENT_PROVIDER: ComponentKind.EXTERNAL,
}

SERVICES = tuple(item for item in ComponentId if item not in _DEPENDENCY_KINDS)


def kind_of(component: ComponentId) -> ComponentKind:
    return _DEPENDENCY_KINDS.get(component, ComponentKind.SERVICE)
