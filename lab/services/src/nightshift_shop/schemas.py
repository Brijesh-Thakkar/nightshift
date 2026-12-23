"""What the services send each other. Unknown fields are refused."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
MAX_ITEMS = 50
MAX_QUANTITY = 20

type ProductId = Annotated[str, StringConstraints(pattern=r"^P[0-9]{5}$")]
type Id = Annotated[str, StringConstraints(pattern=UUID_PATTERN)]
type Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{16,64}$")]
type Quantity = Annotated[int, Field(ge=1, le=MAX_QUANTITY)]
type Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
# No control characters. Postgres can't store a zero byte.
type SearchText = Annotated[
    str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")
]
type Note = Annotated[
    str, StringConstraints(max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")
]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Product(Schema):
    product_id: ProductId
    name: str
    category: str
    description: str
    price_minor: int
    currency: Currency


class ProductPage(Schema):
    items: list[Product]


class CartItem(Schema):
    product_id: ProductId
    quantity: Quantity


class CartQuantity(Schema):
    quantity: Quantity


class Cart(Schema):
    cart_id: Id
    items: list[CartItem]


class ReservationRequest(Schema):
    items: Annotated[list[CartItem], Field(min_length=1, max_length=MAX_ITEMS)]

    @model_validator(mode="after")
    def check_products_differ(self) -> ReservationRequest:
        if len({item.product_id for item in self.items}) != len(self.items):
            raise ValueError("a product may appear only once")
        return self


class Line(Schema):
    product_id: ProductId
    quantity: Quantity
    price_minor: int


class Reservation(Schema):
    reservation_id: Id
    state: Literal["held", "confirmed"]
    lines: list[Line]
    total_minor: int
    currency: Currency


class StockLevel(Schema):
    product_id: ProductId
    available: int
    reserved: int


class PaymentRequest(Schema):
    order_id: Id
    amount_minor: Annotated[int, Field(gt=0)]
    currency: Currency


class PaymentResult(Schema):
    order_id: Id
    result: Literal["paid", "queued"]


class ChargeRequest(Schema):
    amount_minor: Annotated[int, Field(gt=0)]
    currency: Currency


class Charge(Schema):
    charge_id: str
    status: Literal["approved", "declined"]


class OrderRequest(Schema):
    cart_id: Id
    delivery_note: Note | None = None


class Order(Schema):
    order_id: Id
    status: Literal["placed"]
    payment: Literal["paid", "queued"]
    lines: list[Line]
    total_minor: int
    currency: Currency


class OrderPlaced(Schema):
    """The event that is sent when an order was placed."""

    type: Literal["order_placed"] = "order_placed"
    order_id: Id
    item_count: int
    total_minor: int
    currency: Currency
    payment: Literal["paid", "queued"]
