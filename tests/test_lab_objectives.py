"""The objectives and the Prometheus rules that are generated from them (LAB-06)."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from lab_manifests import MANIFESTS
from pydantic import ValidationError

from nightshift_core.alert import Objective
from nightshift_core.components import ComponentId
from nightshift_shop.telemetry import DELIVERY_BUCKETS, DURATION_BUCKETS
from objectives import OUTPUT, SOURCE, Settings, load, render

SCALE = {"s": 1, "m": 60}


def seconds(text: str) -> int:
    return int(text[:-1]) * SCALE[text[-1]]


def rules() -> list[dict[str, Any]]:
    [group] = yaml.safe_load(OUTPUT.read_text(encoding="utf-8"))["groups"]
    found: list[dict[str, Any]] = group["rules"]
    return found


def test_the_rules_are_current() -> None:
    message = "rules.yaml is stale. Run 'make lab-rules'."
    assert OUTPUT.read_text(encoding="utf-8") == render(load()), message


def test_the_objectives_are_the_known_ones() -> None:
    """Two come from the PRD. docs/adr/0011-incidents.md explains the third."""
    found = {item.id: item for item in load().objectives}
    assert set(found) == {str(item) for item in Objective}
    assert found["checkout_success"].target == 99
    assert found["gateway_p95_latency"].target == 500
    assert found["gateway_p95_latency"].percentile == 95
    assert found["order_notification"].target == 99
    assert found["order_notification"].within_s == 30
    assert {item.service for item in found.values()} <= {str(x) for x in ComponentId}


def test_the_latency_target_is_a_bucket_boundary() -> None:
    """Otherwise Prometheus could not count what took longer."""
    for item in load().objectives:
        if item.kind == "latency":
            assert item.target / 1000 in DURATION_BUCKETS
        if item.within_s is not None:
            assert item.within_s in DELIVERY_BUCKETS


def test_the_windows_fit_a_short_run() -> None:
    settings = load()
    manifests = (MANIFESTS / "shop" / "services.yaml").read_text(encoding="utf-8")
    [interval] = set(
        re.findall(r'SHOP_METRIC_INTERVAL_S\n\s+value: "(\d+)"', manifests)
    )
    for rate in settings.burn_rates:
        # LAB-10 records at least 6 minutes of trouble.
        assert seconds(rate.long) <= 360
        assert seconds(rate.short) < seconds(rate.long)
        # rate() needs two samples. Four allow for late ones.
        assert seconds(rate.short) >= 4 * int(interval)
        for item in settings.objectives:
            # Above 1, the alert could never fire.
            assert rate.factor * item.budget < 1


def test_a_fall_of_two_points_is_enough_for_an_alert() -> None:
    """LAB-12 keeps an incident from that point on, so an alert must exist."""
    settings = load()
    lowest = min(rate.factor for rate in settings.burn_rates)
    for item in settings.objectives:
        if item.kind != "latency":
            assert lowest * item.budget <= 0.02 + 1e-9


def test_each_objective_has_an_alert_for_each_burn_rate() -> None:
    settings = load()
    alerts = [rule for rule in rules() if "alert" in rule]
    assert len(alerts) == len(settings.objectives) * len(settings.burn_rates)
    for alert in alerts:
        assert alert["labels"]["objective"] in {str(item) for item in Objective}
        assert alert["labels"]["service"] in {str(item) for item in ComponentId}
        assert alert["expr"].count(" and ") == 1


def test_every_recorded_series_that_an_alert_uses_exists() -> None:
    recorded = {rule["record"] for rule in rules() if "record" in rule}
    used = {
        name
        for rule in rules()
        if "alert" in rule
        for name in re.findall(r"objective:\w+:\w+", rule["expr"])
    }
    assert used and used <= recorded


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("target: 99 ", "target: 101 "),
        ("route: /api/orders", 'route: /api/orders"}'),
        ("alert: GatewayLatencyHigh", "alert: Gateway Latency"),
        ("long: 2m", "long: 2 minutes"),
        ("percentile: 95", "percentile: 95\n    surprise: 1"),
        ("    percentile: 95\n", ""),
        ("    within_s: 30\n", ""),
        ("percentile: 95", "percentile: 95\n    within_s: 30"),
    ],
)
def test_refuses_settings_that_make_no_sense(
    old: str, new: str, tmp_path: Path
) -> None:
    text = SOURCE.read_text(encoding="utf-8")
    assert old in text
    changed = tmp_path / "objectives.yaml"
    changed.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValidationError):
        load(changed)


def test_the_settings_are_strict() -> None:
    assert Settings.model_config["extra"] == "forbid"
