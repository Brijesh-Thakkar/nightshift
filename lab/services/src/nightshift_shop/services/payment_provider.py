"""Stands in for an external payment company.

Its answer depends only on the key, so a repeated request gets the same answer.
"""

import asyncio
import hashlib
from typing import Annotated

from fastapi import APIRouter, FastAPI, Header
from pydantic import Field

from nightshift_shop.retry import RANDOM
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import Charge, ChargeRequest, Key
from nightshift_shop.settings import ServiceSettings


class ProviderSettings(ServiceSettings):
    response_ms: float = Field(default=120, ge=0, le=60_000)
    # Response times spread this far to each side.
    response_spread: float = Field(default=0.2, ge=0, le=1)
    decline_percent: float = Field(default=1.0, ge=0, le=100)


def create_app(settings: ProviderSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("payment-provider", settings, parts)
    router = APIRouter()

    @router.post("/charges")
    async def charge(
        body: ChargeRequest, idempotency_key: Annotated[Key, Header()]
    ) -> Charge:
        spread = RANDOM.uniform(-settings.response_spread, settings.response_spread)
        await asyncio.sleep(settings.response_ms / 1000 * (1 + spread))
        digest = hashlib.sha256(idempotency_key.encode()).digest()
        declined = int.from_bytes(digest[:4]) / 2**32 < settings.decline_percent / 100
        return Charge(
            charge_id=digest.hex()[:32],
            status="declined" if declined else "approved",
        )

    return runtime.app(router)
