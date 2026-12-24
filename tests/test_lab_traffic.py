"""The load: its size, its shape and how long the stock lasts (LAB-05)."""

import json
import re

import pytest
from lab_manifests import MANIFESTS

from nightshift_shop.schemas import OrderRequest
from nightshift_shop.seed import products
from traffic import CATALOGUE, FOLDER, load, orders_per_second, render, stock_hours

SCRIPT = (FOLDER / "visits.js").read_text(encoding="utf-8")


def test_the_catalogue_file_is_current() -> None:
    message = "catalogue.json is stale. Run 'make lab-traffic'."
    assert CATALOGUE.read_text(encoding="utf-8") == render(), message


def test_the_catalogue_points_at_the_right_products() -> None:
    by_id = {product.product_id: product.name.lower() for product in products()}
    items = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    assert len(items) == 100
    for item in items:
        for number in (item["first"], item["first"] + 19):
            assert item["name"] in by_id[f"P{number:05}"]


def test_the_rate_is_about_20_requests_a_second() -> None:
    settings = load()
    assert settings.requests_per_second == 20
    assert sum(settings.visits.values()) == pytest.approx(1)
    assert 0.5 < orders_per_second(settings) < 1.5


def test_the_shape_is_a_day() -> None:
    hours = load().hours
    assert len(hours) == 24
    # The average is 1, so the average rate stays the one that was asked for.
    assert sum(hours) / 24 == pytest.approx(1, abs=0.001)
    night, evening = max(hours[1:5]), max(hours[18:21])
    assert evening > 3 * night
    # The lab is measured from its first minute, so the day starts at a normal hour.
    assert 0.9 <= hours[load().first_hour] <= 1.2


def test_the_stock_lasts_much_longer_than_a_run() -> None:
    # A runner's job ends after 6 hours at the latest.
    assert stock_hours(load()).first_product > 6


def test_the_script_has_the_same_number_of_requests_for_each_visit() -> None:
    """traffic.py needs these numbers to turn requests a second into visits."""
    settings = load()
    for name in settings.visits:
        [body] = re.findall(rf"^function {name}\(.*?^}}", SCRIPT, re.M | re.S)
        calls = len(re.findall(r"\b(?:get|put|post)\(", body))
        if name == "order":
            # The basket is filled in a loop.
            calls += settings.lines_per_order - 1
        assert calls == settings.requests_per_visit[name], name


def test_every_visit_is_repeatable() -> None:
    for word in ("Math.random", "uuidv4", "randomSeed"):
        assert word not in SCRIPT


def test_the_script_sends_realistic_text() -> None:
    settings = json.loads((FOLDER / "traffic.json").read_text(encoding="utf-8"))
    assert len(settings["user_agents"]) >= 6
    assert all(text.startswith("Mozilla/5.0 (") for text in settings["user_agents"])
    assert len(settings["delivery_notes"]) >= 10
    cart = "00000000-0000-4000-8000-000000000000"
    for note in settings["delivery_notes"]:
        OrderRequest(cart_id=cart, delivery_note=note)


def test_the_script_is_where_the_manifest_expects_it() -> None:
    assert FOLDER == MANIFESTS / "traffic"
