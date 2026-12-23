"""Cart contents, in Redis."""

from fastapi import APIRouter, FastAPI
from pydantic import Field

from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.redis_store import RedisStore
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import (
    MAX_ITEMS,
    Cart,
    CartItem,
    CartQuantity,
    Id,
    ProductId,
)
from nightshift_shop.settings import RedisSettings


class CartSettings(RedisSettings):
    cart_ttl_s: int = Field(default=86_400, ge=60, le=2_592_000)


class Carts:
    def __init__(self, runtime: Runtime, settings: CartSettings) -> None:
        self.store = RedisStore(runtime, settings)
        self.ttl = settings.cart_ttl_s

    async def read(self, cart_id: str) -> Cart:
        with self.store.errors_hidden():
            found = await self.store.client.hgetall(f"cart:{cart_id}")
        return Cart(
            cart_id=cart_id,
            items=[
                CartItem(product_id=str(product), quantity=int(quantity))
                for product, quantity in sorted(found.items())
            ],
        )

    async def put(self, cart_id: str, product_id: str, quantity: int) -> Cart:
        name = f"cart:{cart_id}"
        with self.store.errors_hidden():
            async with self.store.client.pipeline(transaction=True) as pipeline:
                pipeline.hset(name, product_id, str(quantity))
                pipeline.hlen(name)
                pipeline.expire(name, self.ttl)
                added, size, _ = await pipeline.execute()
            if added and size > MAX_ITEMS:
                await self.store.client.hdel(name, product_id)
                raise ServiceError(409, ErrorCode.CART_FULL, "The cart is full.")
        return await self.read(cart_id)

    async def remove(self, cart_id: str, product_id: str) -> Cart:
        with self.store.errors_hidden():
            await self.store.client.hdel(f"cart:{cart_id}", product_id)
        return await self.read(cart_id)

    async def clear(self, cart_id: str) -> None:
        with self.store.errors_hidden():
            await self.store.client.delete(f"cart:{cart_id}")


def create_app(settings: CartSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("cart", settings, parts)
    carts = Carts(runtime, settings)
    router = APIRouter()

    @router.get("/carts/{cart_id}")
    async def read(cart_id: Id) -> Cart:
        return await carts.read(cart_id)

    @router.delete("/carts/{cart_id}", status_code=204)
    async def clear(cart_id: Id) -> None:
        await carts.clear(cart_id)

    @router.put("/carts/{cart_id}/items/{product_id}")
    async def put(cart_id: Id, product_id: ProductId, body: CartQuantity) -> Cart:
        return await carts.put(cart_id, product_id, body.quantity)

    @router.delete("/carts/{cart_id}/items/{product_id}")
    async def remove(cart_id: Id, product_id: ProductId) -> Cart:
        return await carts.remove(cart_id, product_id)

    return runtime.app(router)
