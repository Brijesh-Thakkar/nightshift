"""Call the public run endpoints in tests, as the edge does."""

import asyncio
from collections.abc import Sequence
from uuid import uuid4

import httpx
from fastapi import FastAPI
from run_rows import INCIDENT
from signed_client import EdgeSigner

from nightshift_api.task_queue import QueueUnavailable

EDGE = EdgeSigner(bytes.fromhex("ab" * 32))


class FakeQueue:
    def __init__(self, *, works: bool = True) -> None:
        self.works = works
        self.added: list[str] = []

    async def add(self, run_id: str) -> None:
        if not self.works:
            raise QueueUnavailable("HTTP 503")
        self.added.append(run_id)


def wish(address: str = "198.51.100.7", **changes: object) -> dict[str, object]:
    """The body of a start, with a new key and a new token."""
    return {
        "incident_id": INCIDENT,
        "idempotency_key": str(uuid4()),
        "visitor_address": address,
        "challenge_sha256": uuid4().hex * 2,
        **changes,
    }


def client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", auth=EDGE
    )


def start(app: FastAPI, *bodies: dict[str, object]) -> list[httpx.Response]:
    """Send every start at the same time."""

    async def go() -> list[httpx.Response]:
        async with app.router.lifespan_context(app), client(app) as edge:
            return await asyncio.gather(
                *(edge.post("/api/v1/runs", json=body) for body in bodies)
            )

    return asyncio.run(go())


def read(app: FastAPI, *paths: str) -> list[httpx.Response]:
    async def go() -> list[httpx.Response]:
        async with app.router.lifespan_context(app), client(app) as edge:
            return [await edge.get(path) for path in paths]

    return asyncio.run(go())


def codes(answers: Sequence[httpx.Response]) -> list[str]:
    """The error code of each answer, or "started"."""
    return sorted(
        "started" if item.status_code == 202 else item.json()["code"]
        for item in answers
    )
