"""Who may call each route (SEC-04). Access is denied unless a route declares it."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum

from fastapi import Depends, FastAPI
from fastapi.params import Depends as DependsMarker
from fastapi.routing import APIRoute, APIRouter, _IncludedRouter, iter_route_contexts
from starlette.routing import BaseRoute

from nightshift_api.errors import ApiError, ErrorCode


class Policy(StrEnum):
    PLATFORM = "platform"
    PUBLIC = "public"
    OPERATOR = "operator"
    GITHUB_OIDC = "github_oidc"
    CLOUD_TASKS = "cloud_tasks"


# The other policies need sign-in or token checks that don't exist yet.
USABLE = frozenset({Policy.PLATFORM, Policy.PUBLIC})


class RoutePolicyError(RuntimeError):
    """A route can't be proven to have exactly one policy, so the app must not run."""


@dataclass(frozen=True)
class AccessCheck:
    policy: Policy

    async def __call__(self) -> None:
        if self.policy not in USABLE:
            raise ApiError(403, ErrorCode.FORBIDDEN, "Access denied.")


@dataclass(frozen=True)
class DeclaredRoute:
    path: str
    methods: frozenset[str]
    policy: Policy


def access(policy: Policy) -> DependsMarker:
    """Declare a route's policy: `dependencies=[access(Policy.PUBLIC)]`."""
    marker: DependsMarker = Depends(AccessCheck(policy))
    return marker


def declared_routes(app: FastAPI) -> list[DeclaredRoute]:
    """List every route with its policy, or raise RoutePolicyError."""
    checked = {id(route): policy_of(route) for route in walk(app.router)}
    found = []
    # FastAPI resolves the full path. It silently drops route types it doesn't
    # know, so walk() above must have accepted every route first.
    for context in iter_route_contexts(app.routes):
        if context.path is None or context.methods is None:
            raise RoutePolicyError(f"unreadable route: {context.original_route!r}")
        found.append(
            DeclaredRoute(
                path=context.path,
                methods=frozenset(context.methods),
                policy=checked[id(context.original_route)],
            )
        )
    return found


def walk(router: APIRouter) -> Iterator[APIRoute]:
    """Yield every route, going into included routers at any depth.

    `app.routes` shows an included router as one object, and frontend routes live in
    a separate list. Both use private FastAPI names, so an incompatible FastAPI
    release breaks loudly here.
    """
    routes: Sequence[BaseRoute] = [*router.routes, *router._low_priority_routes]
    for route in routes:
        if isinstance(route, _IncludedRouter):
            yield from walk(route.original_router)
        elif isinstance(route, APIRoute):
            yield route
        else:
            raise RoutePolicyError(f"unknown route type: {type(route).__name__}")


def policy_of(route: APIRoute) -> Policy:
    policies = [
        dependency.dependency.policy
        for dependency in route.dependencies
        if isinstance(dependency.dependency, AccessCheck)
    ]
    if len(policies) != 1:
        raise RoutePolicyError(f"{route.path} declares {len(policies)} policies, not 1")
    return policies[0]
