"""Stock reservations, in Postgres.

A reservation is held, then confirmed or released. Every step can be repeated safely.
Rows are always locked in the same order: the reservation, then the stock by product.
"""

import asyncio

from fastapi import APIRouter, FastAPI
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from pydantic import Field

from nightshift_shop.database import Database
from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import (
    CartItem,
    Id,
    Line,
    ProductId,
    Reservation,
    ReservationRequest,
    StockLevel,
)
from nightshift_shop.settings import DatabaseSettings

type Connection = AsyncConnection[DictRow]


class InventorySettings(DatabaseSettings):
    # Stock comes back after this time if the order was never finished.
    reservation_ttl_s: float = Field(default=900, gt=0, le=86_400)
    expiry_interval_s: float = Field(default=30, gt=0, le=3600)


class Inventory:
    def __init__(self, runtime: Runtime, settings: InventorySettings) -> None:
        self.runtime = runtime
        self.settings = settings
        self.database = Database(runtime, settings)

    async def reserve(self, reservation_id: str, items: list[CartItem]) -> Reservation:
        async with self.database.transaction() as connection:
            # A new reservation starts as released, so both cases continue alike.
            await connection.execute(
                "INSERT INTO inventory.reservations (reservation_id, state, expires_at)"
                " VALUES (%s, 'released', now()) ON CONFLICT DO NOTHING",
                (reservation_id,),
            )
            state = await self.lock(connection, reservation_id)
            if state == "released":
                await self.hold(connection, reservation_id, items)
            return await self.load(connection, reservation_id)

    async def hold(
        self, connection: Connection, reservation_id: str, items: list[CartItem]
    ) -> None:
        wanted = {item.product_id: item.quantity for item in items}
        cursor = await connection.execute(
            "SELECT product_id, available FROM inventory.stock"
            " WHERE product_id = ANY(%s) ORDER BY product_id FOR UPDATE",
            (list(wanted),),
        )
        available = {
            row["product_id"]: row["available"] for row in await cursor.fetchall()
        }
        if len(available) != len(wanted):
            raise ServiceError(
                409, ErrorCode.UNKNOWN_PRODUCT, "A product is no longer sold."
            )
        if any(available[name] < quantity for name, quantity in wanted.items()):
            raise ServiceError(
                409, ErrorCode.OUT_OF_STOCK, "There is not enough stock."
            )
        await connection.execute(
            "DELETE FROM inventory.reservation_lines WHERE reservation_id = %s",
            (reservation_id,),
        )
        await connection.execute(
            "INSERT INTO inventory.reservation_lines"
            " (reservation_id, product_id, quantity, price_minor)"
            " SELECT %s, product_id, wanted.quantity, stock.price_minor"
            " FROM unnest(%s::text[], %s::int[]) AS wanted (product_id, quantity)"
            " JOIN inventory.stock USING (product_id)",
            (reservation_id, list(wanted), list(wanted.values())),
        )
        await connection.execute(
            "UPDATE inventory.stock SET available = available - quantity,"
            " reserved = reserved + quantity"
            " FROM inventory.reservation_lines AS line"
            " WHERE line.reservation_id = %s AND line.product_id = stock.product_id",
            (reservation_id,),
        )
        await connection.execute(
            "UPDATE inventory.reservations SET state = 'held',"
            " expires_at = now() + make_interval(secs => %s)"
            " WHERE reservation_id = %s",
            (self.settings.reservation_ttl_s, reservation_id),
        )

    async def confirm(self, reservation_id: str) -> Reservation:
        async with self.database.transaction() as connection:
            state = await self.lock(connection, reservation_id)
            if state not in ("held", "confirmed"):
                raise ServiceError(
                    409, ErrorCode.RESERVATION_CLOSED, "The reservation has ended."
                )
            if state == "held":
                await self.lock_stock(connection, reservation_id)
                await connection.execute(
                    "UPDATE inventory.stock SET reserved = reserved - quantity"
                    " FROM inventory.reservation_lines AS line"
                    " WHERE line.reservation_id = %s"
                    " AND line.product_id = stock.product_id",
                    (reservation_id,),
                )
                await self.close(connection, reservation_id, "confirmed")
            return await self.load(connection, reservation_id)

    async def release(self, reservation_id: str, *, only_expired: bool = False) -> bool:
        """Put the stock back, and say whether there was anything to put back."""
        async with self.database.transaction() as connection:
            state = await self.lock(connection, reservation_id)
            open_states = ("held",) if only_expired else ("held", "confirmed")
            if state not in open_states:
                return False
            await self.lock_stock(connection, reservation_id)
            await connection.execute(
                "UPDATE inventory.stock SET available = available + quantity,"
                " reserved = reserved - CASE WHEN %s THEN quantity ELSE 0 END"
                " FROM inventory.reservation_lines AS line"
                " WHERE line.reservation_id = %s"
                " AND line.product_id = stock.product_id",
                (state == "held", reservation_id),
            )
            await self.close(connection, reservation_id, "released")
        return True

    async def lock(self, connection: Connection, reservation_id: str) -> str | None:
        cursor = await connection.execute(
            "SELECT state FROM inventory.reservations"
            " WHERE reservation_id = %s FOR UPDATE",
            (reservation_id,),
        )
        row = await cursor.fetchone()
        return str(row["state"]) if row else None

    async def lock_stock(self, connection: Connection, reservation_id: str) -> None:
        await connection.execute(
            "SELECT 1 FROM inventory.stock WHERE product_id IN ("
            " SELECT product_id FROM inventory.reservation_lines"
            " WHERE reservation_id = %s) ORDER BY product_id FOR UPDATE",
            (reservation_id,),
        )

    async def close(
        self, connection: Connection, reservation_id: str, state: str
    ) -> None:
        await connection.execute(
            "UPDATE inventory.reservations SET state = %s WHERE reservation_id = %s",
            (state, reservation_id),
        )

    async def load(self, connection: Connection, reservation_id: str) -> Reservation:
        cursor = await connection.execute(
            "SELECT state, product_id, quantity, line.price_minor, currency"
            " FROM inventory.reservations"
            " JOIN inventory.reservation_lines AS line USING (reservation_id)"
            " JOIN inventory.stock USING (product_id)"
            " WHERE reservation_id = %s ORDER BY product_id",
            (reservation_id,),
        )
        rows = await cursor.fetchall()
        lines = [
            Line(
                product_id=row["product_id"],
                quantity=row["quantity"],
                price_minor=row["price_minor"],
            )
            for row in rows
        ]
        return Reservation(
            reservation_id=reservation_id,
            state=rows[0]["state"],
            lines=lines,
            total_minor=sum(line.price_minor * line.quantity for line in lines),
            currency=rows[0]["currency"],
        )

    async def level(self, product_id: str) -> StockLevel:
        async with self.database.transaction() as connection:
            cursor = await connection.execute(
                "SELECT product_id, available, reserved FROM inventory.stock"
                " WHERE product_id = %s",
                (product_id,),
            )
            row = await cursor.fetchone()
        if row is None:
            raise ServiceError(404, ErrorCode.NOT_FOUND, "No such product.")
        return StockLevel.model_validate(row)

    async def expire_forever(self) -> None:
        while True:
            await asyncio.sleep(self.settings.expiry_interval_s)
            try:
                with self.runtime.telemetry.quiet():
                    await self.expire()
            except ServiceError:
                continue  # Already logged. The next round tries again.

    async def expire(self) -> None:
        async with self.database.transaction() as connection:
            cursor = await connection.execute(
                "SELECT reservation_id FROM inventory.reservations"
                " WHERE state = 'held' AND expires_at < now()"
                " ORDER BY expires_at LIMIT 100"
            )
            expired = [str(row["reservation_id"]) for row in await cursor.fetchall()]
        released = [
            name for name in expired if await self.release(name, only_expired=True)
        ]
        if released:
            self.runtime.log.warning(
                "reservations_expired",
                "Unfinished reservations expired.",
                count=len(released),
            )


def create_app(settings: InventorySettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("inventory", settings, parts)
    inventory = Inventory(runtime, settings)
    runtime.background(inventory.expire_forever)
    router = APIRouter()

    @router.put("/reservations/{reservation_id}")
    async def reserve(reservation_id: Id, body: ReservationRequest) -> Reservation:
        return await inventory.reserve(reservation_id, body.items)

    @router.put("/reservations/{reservation_id}/confirmation")
    async def confirm(reservation_id: Id) -> Reservation:
        return await inventory.confirm(reservation_id)

    @router.delete("/reservations/{reservation_id}", status_code=204)
    async def release(reservation_id: Id) -> None:
        if await inventory.release(reservation_id):
            runtime.log.info(
                "stock_released", "Stock released.", order_id=reservation_id
            )

    @router.get("/stock/{product_id}")
    async def level(product_id: ProductId) -> StockLevel:
        return await inventory.level(product_id)

    return runtime.app(router)
