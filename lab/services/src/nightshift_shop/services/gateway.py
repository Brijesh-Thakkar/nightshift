"""The only public entry. It checks each request and passes it to one service."""

from typing import Annotated

from fastapi import APIRouter, FastAPI, Header, Query
from pydantic import Field, HttpUrl

from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import (
    Cart,
    CartQuantity,
    Id,
    Key,
    Order,
    OrderRequest,
    Product,
    ProductId,
    ProductPage,
    SearchText,
)
from nightshift_shop.settings import ServiceSettings

CART = "/carts/{cart_id}"
CART_ITEM = "/carts/{cart_id}/items/{product_id}"


class GatewaySettings(ServiceSettings):
    catalog_url: HttpUrl
    cart_url: HttpUrl
    checkout_url: HttpUrl
    # Longer than checkout's own limit, so checkout normally gives the answer.
    checkout_timeout_s: float = Field(default=10.0, gt=0, le=30)


def create_app(settings: GatewaySettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("gateway", settings, parts, public=True)
    timeout = settings.upstream_timeout_s
    catalog = runtime.upstream("catalog", str(settings.catalog_url), timeout)
    carts = runtime.upstream("cart", str(settings.cart_url), timeout)
    checkout = runtime.upstream(
        "checkout", str(settings.checkout_url), settings.checkout_timeout_s
    )
    router = APIRouter()

    @router.get("/api/products")
    async def search(
        q: SearchText | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        offset: Annotated[int, Query(ge=0, le=1000)] = 0,
    ) -> ProductPage:
        query: dict[str, str | int] = {"limit": limit, "offset": offset}
        if q is not None:
            query["q"] = q
        return await catalog.get("/products", ProductPage, query=query)

    @router.get("/api/products/{product_id}")
    async def product(product_id: ProductId) -> Product:
        path = {"product_id": product_id}
        return await catalog.get("/products/{product_id}", Product, path=path)

    @router.get("/api/carts/{cart_id}")
    async def read_cart(cart_id: Id) -> Cart:
        return await carts.get(CART, Cart, path={"cart_id": cart_id})

    @router.delete("/api/carts/{cart_id}", status_code=204)
    async def clear_cart(cart_id: Id) -> None:
        await carts.call("DELETE", CART, None, path={"cart_id": cart_id})

    @router.put("/api/carts/{cart_id}/items/{product_id}")
    async def put_item(cart_id: Id, product_id: ProductId, body: CartQuantity) -> Cart:
        path = {"cart_id": cart_id, "product_id": product_id}
        return carts.required(
            await carts.call("PUT", CART_ITEM, Cart, path=path, body=body)
        )

    @router.delete("/api/carts/{cart_id}/items/{product_id}")
    async def remove_item(cart_id: Id, product_id: ProductId) -> Cart:
        path = {"cart_id": cart_id, "product_id": product_id}
        return carts.required(await carts.call("DELETE", CART_ITEM, Cart, path=path))

    @router.post("/api/orders", status_code=201)
    async def place_order(
        body: OrderRequest, idempotency_key: Annotated[Key, Header()]
    ) -> Order:
        headers = {"Idempotency-Key": idempotency_key}
        return checkout.required(
            await checkout.call("POST", "/orders", Order, body=body, headers=headers)
        )

    @router.get("/api/orders/{order_id}")
    async def read_order(order_id: Id) -> Order:
        path = {"order_id": order_id}
        return await checkout.get("/orders/{order_id}", Order, path=path)

    return runtime.app(router)
