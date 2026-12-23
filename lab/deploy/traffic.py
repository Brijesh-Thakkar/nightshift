"""Facts about the load that the k6 script puts on the shop (LAB-05).

`make lab-traffic` writes catalogue.json, which gives the script the items that
customers look for, and prints how long the stock lasts.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from nightshift_shop.seed import ITEMS, products

FOLDER = Path(__file__).resolve().parent / "manifests" / "traffic"
CATALOGUE = FOLDER / "catalogue.json"
# Each item is sold in 5 styles and 4 sizes, with product IDs in a row.
VARIANTS = 20
# Mixes the categories. Any number that shares no factor with the 100 items would do.
STEP = 37

type Visit = Literal["browse", "basket", "order"]
type Texts = Annotated[tuple[str, ...], Field(min_length=1)]


class Traffic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    seed: int
    requests_per_second: Annotated[float, Field(gt=0, le=100)]
    day_minutes: Annotated[int, Field(ge=1)]
    days: Annotated[int, Field(ge=1)]
    first_hour: Annotated[int, Field(ge=0, le=23)]
    hours: Annotated[tuple[float, ...], Field(min_length=24, max_length=24)]
    visits: dict[Visit, float]
    requests_per_visit: dict[Visit, int]
    lines_per_order: int
    quantities: Annotated[tuple[int, ...], Field(min_length=1)]
    popularity_offset: Annotated[int, Field(ge=1)]
    delivery_note_share: Annotated[float, Field(ge=0, le=1)]
    think_seconds: tuple[float, float]
    styles: Texts
    other_searches: Texts
    user_agents: Texts
    delivery_notes: Texts


@dataclass(frozen=True)
class StockHours:
    first_product: float
    product_id: str
    half_of_products: float


def load() -> Traffic:
    text = (FOLDER / "traffic.json").read_text(encoding="utf-8")
    return Traffic.model_validate_json(text)


def catalogue() -> list[dict[str, str | int]]:
    """Return the items, the most popular one first."""
    names = [name.lower() for items in ITEMS.values() for name in items]
    order = [(rank * STEP) % len(names) for rank in range(len(names))]
    return [{"name": names[i], "first": i * VARIANTS + 1} for i in order]


def render() -> str:
    lines = ",\n".join(f"  {json.dumps(item)}" for item in catalogue())
    return f"[\n{lines}\n]\n"


def orders_per_second(traffic: Traffic) -> float:
    per_visit = sum(
        share * traffic.requests_per_visit[name]
        for name, share in traffic.visits.items()
    )
    return traffic.requests_per_second / per_visit * traffic.visits["order"]


def stock_hours(traffic: Traffic) -> StockHours:
    """Work out when products sell out at the average rate, from the seeded stock."""
    quantity = sum(traffic.quantities) / len(traffic.quantities)
    units = orders_per_second(traffic) * traffic.lines_per_order * quantity
    items = catalogue()
    weights = [1 / (rank + traffic.popularity_offset) for rank in range(len(items))]
    rate = {
        int(item["first"]) + variant: units * weight / sum(weights) / VARIANTS
        for item, weight in zip(items, weights, strict=True)
        for variant in range(VARIANTS)
    }
    hours = sorted(
        (product.stock / rate[int(product.product_id[1:])] / 3600, product.product_id)
        for product in products()
    )
    return StockHours(*hours[0], half_of_products=hours[len(hours) // 2][0])


def main() -> None:
    CATALOGUE.write_text(render(), encoding="utf-8")
    traffic = load()
    lasts = stock_hours(traffic)
    print(f"Orders: {orders_per_second(traffic):.2f} a second on average.")
    print(f"First product sold out: {lasts.product_id}, {lasts.first_product:.1f} h.")
    print(f"Half of the products sold out: {lasts.half_of_products:.0f} h.")


if __name__ == "__main__":
    main()
