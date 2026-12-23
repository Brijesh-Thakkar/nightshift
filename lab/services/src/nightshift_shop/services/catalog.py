"""Product search and detail, from Postgres with a Redis cache."""

import hashlib
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, FastAPI, Query
from pydantic import Field, ValidationError
from redis.exceptions import RedisError

from nightshift_shop.database import Database
from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.redis_store import RedisStore
from nightshift_shop.retry import RANDOM
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import Product, ProductId, ProductPage, Schema, SearchText
from nightshift_shop.settings import DatabaseSettings, RedisSettings

COLUMNS = "product_id, name, category, description, price_minor, currency"
LIST = f"SELECT {COLUMNS} FROM catalog.products"  # noqa: S608  (constant text)


class CatalogSettings(DatabaseSettings, RedisSettings):
    cache_ttl_s: int = Field(default=60, ge=1, le=86_400)
    # Entries live up to this share longer or shorter, so they don't expire together.
    cache_jitter: float = Field(default=0.2, ge=0, le=0.9)


class Catalog:
    def __init__(self, runtime: Runtime, settings: CatalogSettings) -> None:
        self.runtime = runtime
        self.settings = settings
        self.database = Database(runtime, settings)
        # The cache is optional. Without it, everything comes from Postgres.
        self.redis = RedisStore(runtime, settings, required=False)

    async def product(self, product_id: str) -> Product:
        async def load() -> Product:
            async with self.database.transaction() as connection:
                cursor = await connection.execute(
                    f"{LIST} WHERE product_id = %s", (product_id,)
                )
                row = await cursor.fetchone()
            if row is None:
                raise ServiceError(404, ErrorCode.NOT_FOUND, "No such product.")
            return Product.model_validate(row)

        return await self.cached("product", product_id, Product, load)

    async def search(self, text: str | None, limit: int, offset: int) -> ProductPage:
        async def load() -> ProductPage:
            async with self.database.transaction() as connection:
                if text is None:
                    cursor = await connection.execute(
                        f"{LIST} ORDER BY product_id LIMIT %s OFFSET %s",
                        (limit, offset),
                    )
                else:
                    cursor = await connection.execute(
                        f"{LIST}, websearch_to_tsquery('simple', %s) AS query"
                        " WHERE search @@ query"
                        " ORDER BY ts_rank(search, query) DESC, product_id"
                        " LIMIT %s OFFSET %s",
                        (text, limit, offset),
                    )
                rows = await cursor.fetchall()
            return ProductPage(items=[Product.model_validate(row) for row in rows])

        words = hashlib.sha256((text or "").encode()).hexdigest()
        page = await self.cached(
            "search", f"{words}:{limit}:{offset}", ProductPage, load
        )
        self.runtime.log.info(
            "search_performed",
            "Search performed.",
            search_text=text,
            count=len(page.items),
        )
        return page

    async def cached[T: Schema](
        self, cache: str, key: str, model: type[T], load: Callable[[], Awaitable[T]]
    ) -> T:
        name = f"catalog:{cache}:{key}"
        try:
            stored = await self.redis.client.get(name)
        except (RedisError, OSError, TimeoutError) as error:
            self.redis.failed(error)
            self.count(cache, "error")
            return await load()
        if stored is not None:
            try:
                found = model.model_validate_json(stored)
            except ValidationError:
                pass  # Written by another version. Replace it.
            else:
                self.count(cache, "hit")
                return found
        self.count(cache, "miss")
        value = await load()
        spread = RANDOM.uniform(-self.settings.cache_jitter, self.settings.cache_jitter)
        seconds = max(1, round(self.settings.cache_ttl_s * (1 + spread)))
        try:
            await self.redis.client.set(name, value.model_dump_json(), ex=seconds)
        except (RedisError, OSError, TimeoutError) as error:
            self.redis.failed(error)
        return value

    def count(self, cache: str, result: str) -> None:
        self.runtime.metrics.cache.add(1, {"cache": cache, "result": result})


def create_app(settings: CatalogSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("catalog", settings, parts)
    catalog = Catalog(runtime, settings)
    router = APIRouter()

    @router.get("/products")
    async def search(
        q: SearchText | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        offset: Annotated[int, Query(ge=0, le=1000)] = 0,
    ) -> ProductPage:
        return await catalog.search(q, limit, offset)

    @router.get("/products/{product_id}")
    async def product(product_id: ProductId) -> Product:
        return await catalog.product(product_id)

    return runtime.app(router)
