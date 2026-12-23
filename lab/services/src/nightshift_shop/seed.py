"""Synthetic products. Every run makes the same ones, and no name is a real brand."""

import hashlib
from dataclasses import dataclass
from itertools import product as combinations

import psycopg

CURRENCY = "INR"
STYLES = ("Everyday", "Classic", "Value", "Family", "Premium")
SIZES = (("small", 1.0), ("medium", 1.8), ("large", 3.2), ("bulk", 5.5))
# Each category has ten items: 10 x 10 x 5 styles x 4 sizes = 2,000 products.
ITEMS: dict[str, tuple[str, ...]] = {
    "fruit": (
        "Bananas", "Apples", "Oranges", "Mangoes", "Grapes",
        "Papaya", "Guavas", "Pineapple", "Lemons", "Pears",
    ),
    "vegetables": (
        "Potatoes", "Onions", "Tomatoes", "Carrots", "Spinach",
        "Cauliflower", "Cucumber", "Peas", "Cabbage", "Okra",
    ),
    "dairy": (
        "Milk", "Curd", "Paneer", "Butter", "Cheese Slices",
        "Cream", "Ghee", "Buttermilk", "Yoghurt Drink", "Condensed Milk",
    ),
    "bakery": (
        "Bread", "Buns", "Rusk", "Muffins", "Croissants",
        "Pita", "Bagels", "Fruit Cake", "Cookies", "Pizza Base",
    ),
    "staples": (
        "Rice", "Wheat Flour", "Lentils", "Chickpeas", "Sugar",
        "Salt", "Oats", "Semolina", "Kidney Beans", "Millet",
    ),
    "spices": (
        "Turmeric", "Cumin", "Coriander", "Chilli Powder", "Black Pepper",
        "Cardamom", "Cinnamon", "Mustard Seeds", "Cloves", "Fennel",
    ),
    "snacks": (
        "Potato Crisps", "Roasted Peanuts", "Popcorn", "Trail Mix", "Crackers",
        "Banana Chips", "Rice Puffs", "Nachos", "Granola Bars", "Cashews",
    ),
    "drinks": (
        "Orange Juice", "Green Tea", "Black Tea", "Ground Coffee", "Coconut Water",
        "Sparkling Water", "Lemonade", "Mango Drink", "Cocoa Powder", "Cola",
    ),
    "household": (
        "Dish Soap", "Laundry Powder", "Floor Cleaner", "Paper Towels", "Bin Bags",
        "Sponges", "Matches", "Candles", "Foil", "Glass Cleaner",
    ),
    "personal care": (
        "Hand Soap", "Shampoo", "Toothpaste", "Tissues", "Body Lotion",
        "Cotton Buds", "Face Wash", "Hair Oil", "Hand Cream", "Bath Salt",
    ),
}  # fmt: skip
PRODUCT_COUNT = 2000


@dataclass(frozen=True)
class SeedProduct:
    product_id: str
    name: str
    category: str
    description: str
    price_minor: int
    stock: int


def number(text: str, low: int, high: int) -> int:
    """Pick a number from a hash, so it depends on nothing but the text."""
    digest = hashlib.sha256(text.encode()).digest()
    return low + int.from_bytes(digest[:8]) % (high - low + 1)


def products() -> list[SeedProduct]:
    found: list[SeedProduct] = []
    for category, items in ITEMS.items():
        for item, style, (size, factor) in combinations(items, STYLES, SIZES):
            name = f"{style} {item}, {size}"
            price = round(number(item, 20, 250) * factor) * 100
            found.append(
                SeedProduct(
                    product_id=f"P{len(found) + 1:05}",
                    name=name,
                    category=category,
                    description=f"{item} from our {style.lower()} range. Pack: {size}.",
                    price_minor=price,
                    stock=number(name, 200, 2000),
                )
            )
    return found


def seed(url: str) -> int:
    """Insert the products that are missing, and return how many that was."""
    rows = products()
    with psycopg.connect(url, connect_timeout=5) as connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO catalog.products"
                " (product_id, name, category, description, price_minor, currency)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [
                    (p.product_id, p.name, p.category, p.description, p.price_minor,
                     CURRENCY)
                    for p in rows
                ],
            )  # fmt: skip
            added = cursor.rowcount
            cursor.executemany(
                "INSERT INTO inventory.stock"
                " (product_id, available, price_minor, currency)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [(p.product_id, p.stock, p.price_minor, CURRENCY) for p in rows],
            )
    # Without this, the planner guesses until the first automatic analysis.
    with psycopg.connect(url, autocommit=True, connect_timeout=5) as connection:
        connection.execute("ANALYZE catalog.products, inventory.stock")
    return added
