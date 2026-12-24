"""The settings of a change, as the agent's own tool reads them."""

from collections.abc import Callable

import pytest
from test_lab_changes import FakeKubectl, cluster, log

from changes import Change, ChangeLog
from nightshift_recorder.settings_text import settings_text
from nightshift_telemetry.sanitizer import Sanitizer
from nightshift_telemetry.schema import SCHEMA

__all__ = ["cluster", "log"]


@pytest.mark.parametrize(
    ("make", "text"),
    [
        (
            lambda log: log.config("checkout", {"SHOP_POOL_SIZE": "1"}),
            "pool_size: 4 -> 1",
        ),
        (
            lambda log: log.config(
                "checkout", {"SHOP_POOL_SIZE": "1", "SHOP_POOL_TIMEOUT_S": "0.1"}
            ),
            "pool_size: 4 -> 1; pool_timeout_s: 1 -> 0.1",
        ),
        (lambda log: log.deploy("catalog", "0.3.1"), "version: 0.1.0 -> 0.3.1"),
        (lambda log: log.scale("cart", 2), "replicas: 1 -> 2"),
        (
            lambda log: log.flag("payment_fallback", True),
            "payment_fallback: false -> true",
        ),
        (
            lambda log: log.limits("cart", memory="224Mi"),
            "memory_limit: 192Mi -> 224Mi",
        ),
        (
            lambda log: log.limits("cart", cpu="80m"),
            "cpu_limit: 500m -> 80m; cpu_request: 50m -> 20m",
        ),
        (lambda log: log.port("payment", 8081), "target_port: 8080 -> 8081"),
        (
            lambda log: log.store_memory("3000kb", "noeviction"),
            "memory_limit: 160Mi -> 3000Ki",
        ),
    ],
)
def test_a_real_diff_becomes_text_that_the_agent_can_read(
    make: Callable[[ChangeLog], Change], text: str, log: ChangeLog
) -> None:
    change = make(log)
    assert settings_text(change.diff) == text
    settings, hidden = Sanitizer("inc_0001").settings(text)
    assert not hidden
    shown = "; ".join(f"{name}: {old} -> {new}" for name, old, new in settings)
    assert shown == text


def test_an_address_is_kept_but_never_shown(log: ChangeLog) -> None:
    change = log.config("payment", {"SHOP_PROVIDER_URL": "http://cart:8080"})
    text = settings_text(change.diff)
    assert text == "provider_url: http://payment-provider:8080 -> http://cart:8080"
    [(name, old, new)], hidden = Sanitizer("inc_0001").settings(text)
    assert name == "provider_url" and not hidden
    assert old.startswith("VALUE_") and new.startswith("VALUE_")


def test_a_new_setting_has_no_old_value(log: ChangeLog) -> None:
    change = log.config("catalog", {"SHOP_STATEMENT_TIMEOUT_MS": "900"})
    assert settings_text(change.diff) == "statement_timeout_ms: none -> 900"


@pytest.mark.parametrize("diff", ["", "+DROP INDEX x", "+COMMENT ON TABLE x IS 'y: z'"])
def test_a_diff_without_settings_gives_nothing(diff: str) -> None:
    assert settings_text(diff) is None


def test_the_agent_knows_every_setting_of_the_manifests(cluster: FakeKubectl) -> None:
    ignored = {
        "host", "version", "flags_file", "metric_interval_s", "database_url",
        "redis_url", "owner_database_url",
    }  # fmt: skip
    names = {
        entry["name"].removeprefix("SHOP_").lower()
        for (kind, _, _), item in cluster.objects.items()
        if kind == "deployment"
        for entry in item["spec"]["template"]["spec"]["containers"][0].get("env", [])
        if entry["name"].startswith("SHOP_") and "value" in entry
    }
    assert len(names) > 12
    assert names - ignored <= SCHEMA.settings
