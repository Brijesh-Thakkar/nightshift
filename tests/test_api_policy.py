"""Every route must declare who may call it (SEC-04)."""

import asyncio

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from signed_client import EdgeSigner
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from nightshift_api.app import create_app
from nightshift_api.policy import (
    Policy,
    RoutePolicyError,
    access,
    declared_routes,
)
from nightshift_api.settings import Settings

EXPECTED = {
    ("/health", "GET", Policy.PLATFORM),
    ("/healthz", "GET", Policy.PLATFORM),
    ("/readyz", "GET", Policy.PLATFORM),
    ("/api/v1/status", "GET", Policy.PUBLIC),
    ("/api/v1/incidents", "GET", Policy.PUBLIC),
    ("/api/v1/runs", "POST", Policy.PUBLIC),
    ("/api/v1/runs/{run_id}", "GET", Policy.PUBLIC),
    ("/api/v1/runs/{run_id}/events", "GET", Policy.PUBLIC),
    ("/api/v1/benchmarks", "GET", Policy.PUBLIC),
}


async def endpoint() -> None:
    """Do nothing."""


async def start(app: FastAPI) -> None:
    async with app.router.lifespan_context(app):
        pass


def test_exact_set_of_routes(offline_settings: Settings) -> None:
    app = create_app(offline_settings)
    found = declared_routes(app)
    assert {(r.path, method, r.policy) for r in found for method in r.methods} == (
        EXPECTED
    )
    asyncio.run(start(app))


def nested(*, declared: bool) -> APIRouter:
    inner, middle = APIRouter(prefix="/inner"), APIRouter(prefix="/middle")
    dependencies = [access(Policy.PUBLIC)] if declared else []
    inner.add_api_route("/leaf", endpoint, dependencies=dependencies)
    middle.include_router(inner)
    return middle


def test_finds_routes_in_nested_routers() -> None:
    app = FastAPI(openapi_url=None)
    app.include_router(nested(declared=True), prefix="/outer")
    assert [route.path for route in declared_routes(app)] == [
        "/outer/middle/inner/leaf"
    ]


def test_undeclared_route_in_a_nested_router_stops_startup(
    offline_settings: Settings,
) -> None:
    app = create_app(offline_settings)
    app.include_router(nested(declared=False))
    with pytest.raises(RoutePolicyError, match="/leaf"):
        asyncio.run(start(app))


def test_a_policy_on_the_router_is_not_enough() -> None:
    app = FastAPI(openapi_url=None)
    app.include_router(nested(declared=False), dependencies=[access(Policy.PUBLIC)])
    with pytest.raises(RoutePolicyError, match="declares 0 policies"):
        declared_routes(app)


def test_two_policies_are_refused() -> None:
    app = FastAPI(openapi_url=None)
    both = [access(Policy.PUBLIC), access(Policy.OPERATOR)]
    app.add_api_route("/both", endpoint, dependencies=both)
    with pytest.raises(RoutePolicyError, match="declares 2 policies"):
        declared_routes(app)


def test_unknown_route_types_are_refused() -> None:
    plain, mounted, socket = APIRouter(), APIRouter(), APIRouter()
    plain.routes.append(Route("/plain", endpoint))
    mounted.routes.append(Mount("/files", StaticFiles(directory=".", check_dir=False)))
    socket.add_api_websocket_route("/socket", endpoint)
    for router in (plain, mounted, socket):
        app = FastAPI(openapi_url=None)
        app.include_router(router)
        with pytest.raises(RoutePolicyError, match="unknown route type"):
            declared_routes(app)


def test_frontend_routes_are_refused() -> None:
    router = APIRouter()
    router._low_priority_routes.append(Route("/hidden", endpoint))
    app = FastAPI(openapi_url=None)
    app.include_router(router)
    with pytest.raises(RoutePolicyError, match="unknown route type"):
        declared_routes(app)


@pytest.mark.parametrize("policy", list(Policy))
def test_only_platform_and_public_are_usable(
    offline_settings: Settings, policy: Policy
) -> None:
    app = create_app(offline_settings)
    app.add_api_route("/probe", endpoint, dependencies=[access(policy)])

    signer = EdgeSigner(bytes.fromhex("ab" * 32))

    async def call() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", auth=signer
        ) as client:
            return await client.get("/probe", headers={"Authorization": "Bearer x"})

    allowed = policy in (Policy.PLATFORM, Policy.PUBLIC)
    assert asyncio.run(call()).status_code == (200 if allowed else 403)
