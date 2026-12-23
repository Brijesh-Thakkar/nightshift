"""Takes payments through the provider, or queues them when the fallback flag is on."""

from fastapi import APIRouter, FastAPI
from pydantic import Field, HttpUrl

from nightshift_shop.errors import ErrorCode, ServiceError
from nightshift_shop.redis_store import RedisStore
from nightshift_shop.runtime import Parts, Runtime
from nightshift_shop.schemas import (
    Charge,
    ChargeRequest,
    PaymentRequest,
    PaymentResult,
)
from nightshift_shop.settings import RedisSettings
from nightshift_shop.upstream import Rejected, UpstreamError

QUEUE = "payments.queued"
QUEUED_MARK_TTL_S = 604_800


class PaymentSettings(RedisSettings):
    provider_url: HttpUrl
    provider_timeout_s: float = Field(default=3.0, gt=0, le=30)


class Payments:
    def __init__(self, runtime: Runtime, settings: PaymentSettings) -> None:
        self.runtime = runtime
        # Redis is needed only while payments are queued, so it isn't a ready check.
        self.redis = RedisStore(runtime, settings, required=False)
        self.provider = runtime.upstream(
            "payment-provider", str(settings.provider_url), settings.provider_timeout_s
        )

    async def pay(self, request: PaymentRequest) -> PaymentResult:
        if self.runtime.flags.current.payment_fallback:
            await self.queue(request)
            self.count("queued")
            return PaymentResult(order_id=request.order_id, result="queued")
        try:
            charge = self.provider.required(
                await self.provider.call(
                    "POST",
                    "/charges",
                    Charge,
                    body=ChargeRequest(
                        amount_minor=request.amount_minor, currency=request.currency
                    ),
                    # The provider charges once for a key, however often it is sent.
                    headers={"Idempotency-Key": request.order_id},
                )
            )
        except UpstreamError, Rejected:
            self.count("error")
            raise
        if charge.status == "declined":
            self.count("declined")
            self.runtime.log.info(
                "payment_declined",
                "The provider declined a payment.",
                order_id=request.order_id,
            )
            raise ServiceError(
                402, ErrorCode.PAYMENT_DECLINED, "The payment was declined."
            )
        self.count("paid")
        return PaymentResult(order_id=request.order_id, result="paid")

    async def queue(self, request: PaymentRequest) -> None:
        mark = f"payments.queued:{request.order_id}"
        with self.redis.errors_hidden():
            if await self.redis.client.exists(mark):
                return
            payload = {"payload": request.model_dump_json()}
            async with self.redis.client.pipeline(transaction=True) as pipeline:
                pipeline.xadd(QUEUE, {**payload, **self.runtime.telemetry.carrier()})
                pipeline.set(mark, "1", ex=QUEUED_MARK_TTL_S)
                await pipeline.execute()
        self.runtime.log.info(
            "payment_queued",
            "A payment was queued.",
            order_id=request.order_id,
            total_minor=request.amount_minor,
        )

    def count(self, result: str) -> None:
        self.runtime.metrics.payments.add(1, {"result": result})


def create_app(settings: PaymentSettings, parts: Parts | None = None) -> FastAPI:
    runtime = Runtime("payment", settings, parts)
    payments = Payments(runtime, settings)
    router = APIRouter()

    @router.post("/payments")
    async def pay(body: PaymentRequest) -> PaymentResult:
        return await payments.pay(body)

    return runtime.app(router)
