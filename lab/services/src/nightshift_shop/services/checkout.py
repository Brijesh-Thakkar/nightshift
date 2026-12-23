"""Places orders: reads the cart, reserves stock, takes payment and stores the order.

An idempotency key belongs to one order for good. Every step uses that order's ID and
can be repeated, so a retry continues the same order and never makes a second one.
"""

import asyncio
import hashlib
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Header
from opentelemetry.trace import SpanKind
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import Field, HttpUrl

from nightshift_shop.database import Database
from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.redis_store import RedisStore, message
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import (
    Cart,
    CartItem,
    Id,
    Key,
    Line,
    Order,
    OrderPlaced,
    OrderRequest,
    PaymentRequest,
    PaymentResult,
    Reservation,
    ReservationRequest,
)
from nightshift_shop.settings import DatabaseSettings, RedisSettings
from nightshift_shop.upstream import Rejected, UpstreamError

STREAM = "orders.events"
STREAM_LENGTH = 100_000
RELAY_LOCK = 7_406_102
RELAY_BATCH = 20
RESERVATION = "/reservations/{reservation_id}"

# These end an order for good. A retry with the same key gets the same answer.
REFUSALS = {
    ErrorCode.CART_EMPTY: (409, "The cart is empty."),
    ErrorCode.OUT_OF_STOCK: (409, "There is not enough stock."),
    ErrorCode.UNKNOWN_PRODUCT: (409, "A product is no longer sold."),
    ErrorCode.PAYMENT_DECLINED: (402, "The payment was declined."),
}


class CheckoutSettings(DatabaseSettings, RedisSettings):
    cart_url: HttpUrl
    inventory_url: HttpUrl
    payment_url: HttpUrl
    payment_timeout_s: float = Field(default=4.0, gt=0, le=30)
    # The limit for a whole order. The lease must be clearly longer, because another
    # request may take the order over when the lease ends.
    deadline_s: float = Field(default=8.0, gt=0, le=20)
    lease_s: float = Field(default=60.0, ge=40, le=600)
    relay_interval_s: float = Field(default=1.0, gt=0, le=60)


def refusal(code: ErrorCode) -> ServiceError:
    status, text = REFUSALS[code]
    return ServiceError(status, code, text)


class Checkout:
    def __init__(self, runtime: Runtime, settings: CheckoutSettings) -> None:
        self.runtime = runtime
        self.settings = settings
        self.database = Database(runtime, settings)
        # Orders can be placed while Redis is down. Their events are sent later.
        self.redis = RedisStore(runtime, settings, required=False)
        timeout = settings.upstream_timeout_s
        self.cart = runtime.upstream("cart", str(settings.cart_url), timeout)
        self.inventory = runtime.upstream(
            "inventory", str(settings.inventory_url), timeout
        )
        self.payment = runtime.upstream(
            "payment", str(settings.payment_url), settings.payment_timeout_s
        )
        self.new_event = asyncio.Event()

    async def place(self, key: str, request: OrderRequest) -> Order:
        row = await self.claim(key, request)
        if row["status"] == "placed":
            return stored_order(row)
        if row["status"] == "rejected":
            raise refusal(ErrorCode(row["reason"]))
        order_id = str(row["order_id"])
        try:
            async with asyncio.timeout(self.settings.deadline_s):
                order = await self.run(order_id, request, row["lines"])
        except Exception as error:
            await self.record_failure(order_id, error)
            if isinstance(error, TimeoutError):
                raise ServiceError(
                    504, ErrorCode.TIMEOUT, "The order took too long."
                ) from None
            raise
        self.count("placed")
        self.runtime.log.info(
            "order_placed",
            "Order placed.",
            order_id=order_id,
            total_minor=order.total_minor,
            delivery_note=request.delivery_note,
        )
        self.new_event.set()
        await self.clear_cart(request.cart_id)
        return order

    async def claim(self, key: str, request: OrderRequest) -> DictRow:
        """Create the order for a key, or find the one it already belongs to."""
        digest = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
        async with self.database.transaction() as connection:
            created = await connection.execute(
                "INSERT INTO checkout.orders (order_id, idempotency_key,"
                " request_digest, cart_id, delivery_note, status, lease_until)"
                " VALUES (%s, %s, %s, %s, %s, 'failed', now())"
                " ON CONFLICT (idempotency_key) DO NOTHING",
                (uuid4(), key, digest, request.cart_id, request.delivery_note),
            )
            cursor = await connection.execute(
                "SELECT *, lease_until > now() AS leased FROM checkout.orders"
                " WHERE idempotency_key = %s FOR UPDATE",
                (key,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("the order disappeared")
            if created.rowcount == 0 and row["request_digest"] != digest:
                raise ServiceError(
                    422, ErrorCode.KEY_REUSED, "The key belongs to another request."
                )
            if row["status"] in ("placed", "rejected"):
                return row
            if row["status"] == "pending" and row["leased"]:
                raise ServiceError(
                    409, ErrorCode.ORDER_IN_PROGRESS, "The order is being placed."
                )
            await connection.execute(
                "UPDATE checkout.orders SET status = 'pending', reason = NULL,"
                " lease_until = now() + make_interval(secs => %s), updated_at = now()"
                " WHERE order_id = %s",
                (self.settings.lease_s, row["order_id"]),
            )
        return row

    async def run(
        self, order_id: str, request: OrderRequest, stored: list[Any] | None
    ) -> Order:
        items = await self.items(order_id, request.cart_id, stored)
        try:
            reservation = await self.reserve(order_id, items)
            payment = await self.pay(order_id, reservation)
            await self.inventory.call(
                "PUT",
                RESERVATION + "/confirmation",
                Reservation,
                path={"reservation_id": order_id},
            )
            order = Order(
                order_id=order_id,
                status="placed",
                payment=payment.result,
                lines=reservation.lines,
                total_minor=reservation.total_minor,
                currency=reservation.currency,
            )
            await self.store(order)
        except BaseException as error:
            # Even a failed attempt may have reserved something, unless it was refused.
            if not (
                isinstance(error, ServiceError)
                and error.code in (ErrorCode.OUT_OF_STOCK, ErrorCode.UNKNOWN_PRODUCT)
            ):
                await asyncio.shield(self.release(order_id))
            raise
        return order

    async def items(
        self, order_id: str, cart_id: str, stored: list[Any] | None
    ) -> list[CartItem]:
        """Read the cart once. A retry uses the same items, as the payment does."""
        if stored is not None:
            return [CartItem.model_validate(item) for item in stored]
        cart = await self.cart.get("/carts/{cart_id}", Cart, path={"cart_id": cart_id})
        if not cart.items:
            raise refusal(ErrorCode.CART_EMPTY)
        async with self.database.transaction() as connection:
            await connection.execute(
                "UPDATE checkout.orders SET lines = %s WHERE order_id = %s",
                (Jsonb([item.model_dump() for item in cart.items]), order_id),
            )
        return cart.items

    async def reserve(self, order_id: str, items: list[CartItem]) -> Reservation:
        try:
            return self.inventory.required(
                await self.inventory.call(
                    "PUT",
                    RESERVATION,
                    Reservation,
                    path={"reservation_id": order_id},
                    body=ReservationRequest(items=items),
                )
            )
        except Rejected as error:
            if error.code in (ErrorCode.OUT_OF_STOCK, ErrorCode.UNKNOWN_PRODUCT):
                raise refusal(error.code) from None
            raise

    async def pay(self, order_id: str, reservation: Reservation) -> PaymentResult:
        try:
            return self.payment.required(
                await self.payment.call(
                    "POST",
                    "/payments",
                    PaymentResult,
                    body=PaymentRequest(
                        order_id=order_id,
                        amount_minor=reservation.total_minor,
                        currency=reservation.currency,
                    ),
                )
            )
        except Rejected as error:
            if error.code is ErrorCode.PAYMENT_DECLINED:
                raise refusal(error.code) from None
            raise

    async def store(self, order: Order) -> None:
        """Store the order and its event together, so neither exists alone."""
        event = OrderPlaced(
            order_id=order.order_id,
            item_count=sum(line.quantity for line in order.lines),
            total_minor=order.total_minor,
            currency=order.currency,
            payment=order.payment,
        )
        async with self.database.transaction() as connection:
            await connection.execute(
                "UPDATE checkout.orders SET status = 'placed', payment = %s,"
                " lines = %s, total_minor = %s, currency = %s, updated_at = now()"
                " WHERE order_id = %s",
                (
                    order.payment,
                    Jsonb([line.model_dump() for line in order.lines]),
                    order.total_minor,
                    order.currency,
                    order.order_id,
                ),
            )
            await connection.execute(
                "INSERT INTO checkout.outbox (payload, trace_headers) VALUES (%s, %s)",
                (Jsonb(event.model_dump()), Jsonb(self.runtime.telemetry.carrier())),
            )

    async def release(self, order_id: str) -> None:
        try:
            await self.inventory.call(
                "DELETE", RESERVATION, None, path={"reservation_id": order_id}
            )
        except UpstreamError, Rejected:
            # Inventory frees held stock by itself later, but not confirmed stock.
            self.runtime.log.error(
                "stock_release_failed",
                "Reserved stock could not be released.",
                order_id=order_id,
            )

    async def record_failure(self, order_id: str, error: Exception) -> None:
        status, reason, result = "failed", type(error).__name__, "error"
        if isinstance(error, ServiceError) and error.code in REFUSALS:
            status, reason, result = "rejected", str(error.code), str(error.code)
        self.count(result)
        self.runtime.log.warning(
            "order_not_placed",
            "An order was not placed.",
            order_id=order_id,
            reason=reason,
        )
        try:
            async with self.database.transaction() as connection:
                await connection.execute(
                    "UPDATE checkout.orders SET status = %s, reason = %s,"
                    " updated_at = now() WHERE order_id = %s AND status = 'pending'",
                    (status, reason, order_id),
                )
        except ServiceError:
            pass  # Already logged. A retry can take the order over after the lease.

    async def clear_cart(self, cart_id: str) -> None:
        try:
            await self.cart.call(
                "DELETE", "/carts/{cart_id}", None, path={"cart_id": cart_id}
            )
        except UpstreamError, Rejected:
            pass  # Already logged. The order stands, and the cart expires.

    async def read(self, order_id: str) -> Order:
        async with self.database.transaction() as connection:
            cursor = await connection.execute(
                "SELECT * FROM checkout.orders"
                " WHERE order_id = %s AND status = 'placed'",
                (order_id,),
            )
            row = await cursor.fetchone()
        if row is None:
            raise ServiceError(404, ErrorCode.NOT_FOUND, "No such order.")
        return stored_order(row)

    async def relay_forever(self) -> None:
        """Send stored events to the stream. Nothing is lost while Redis is down."""
        while True:
            try:
                sent = await self.relay()
            except ServiceError:
                sent = 0  # Already logged.
                await asyncio.sleep(self.settings.relay_interval_s)
            if sent == RELAY_BATCH:
                continue
            try:
                async with asyncio.timeout(self.settings.relay_interval_s):
                    await self.new_event.wait()
            except TimeoutError:
                pass
            self.new_event.clear()

    async def relay(self) -> int:
        telemetry = self.runtime.telemetry
        async with self.database.transaction() as connection:
            with telemetry.quiet():
                rows = await self.unsent(connection)
            if not rows:
                return 0
            for event in rows:
                with (
                    telemetry.tracer.start_as_current_span(
                        "publish orders.events",
                        context=telemetry.context_from(event["trace_headers"]),
                        kind=SpanKind.PRODUCER,
                    ),
                    self.redis.errors_hidden(),
                ):
                    # A crash before the commit sends it again. The notifier copes.
                    await self.redis.client.xadd(
                        STREAM,
                        message(
                            OrderPlaced.model_validate(event["payload"]),
                            telemetry.carrier(),
                        ),
                        maxlen=STREAM_LENGTH,
                    )
            with telemetry.quiet():
                await connection.execute(
                    "DELETE FROM checkout.outbox WHERE event_id = ANY(%s)",
                    ([event["event_id"] for event in rows],),
                )
        return len(rows)

    async def unsent(self, connection: AsyncConnection[DictRow]) -> list[DictRow]:
        # One relay at a time, so events keep their order.
        cursor = await connection.execute(
            "SELECT pg_try_advisory_xact_lock(%s) AS locked", (RELAY_LOCK,)
        )
        row = await cursor.fetchone()
        if row is None or not row["locked"]:
            return []
        cursor = await connection.execute(
            "SELECT event_id, payload, trace_headers FROM checkout.outbox"
            " ORDER BY event_id LIMIT %s",
            (RELAY_BATCH,),
        )
        return await cursor.fetchall()

    def count(self, result: str) -> None:
        self.runtime.metrics.orders.add(1, {"result": result})


def stored_order(row: DictRow) -> Order:
    return Order(
        order_id=str(row["order_id"]),
        status="placed",
        payment=row["payment"],
        lines=[Line.model_validate(line) for line in row["lines"]],
        total_minor=row["total_minor"],
        currency=row["currency"],
    )


def create_app(settings: CheckoutSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("checkout", settings, parts)
    checkout = Checkout(runtime, settings)
    runtime.background(checkout.relay_forever)
    router = APIRouter()

    @router.post("/orders", status_code=201)
    async def place(
        body: OrderRequest, idempotency_key: Annotated[Key, Header()]
    ) -> Order:
        return await checkout.place(idempotency_key, body)

    @router.get("/orders/{order_id}")
    async def read(order_id: Id) -> Order:
        return await checkout.read(order_id)

    return runtime.app(router)
