"""The change tool: every change is made and recorded, and no secret is (LAB-04).

A small stand-in for the Kubernetes API is used here. CI runs the tool for real.
"""

import copy
import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from lab_manifests import items, one
from pydantic import TypeAdapter

from changes import MAX_DIFF, ChangeError, ChangeLog, Kind, Role, masked, parser, run
from kubectl import Kubectl, LabError, Object
from nightshift_core.model import ChangeId

KINDS = ("Deployment", "ConfigMap", "Service", "NetworkPolicy")
NOW = datetime(2026, 12, 24, 9, 30, tzinfo=UTC)
PASSWORD = "hunter2hunter2"  # noqa: S105  (a marker the tests search for)


class FakeKubectl(Kubectl):
    """Keeps objects in memory, and refuses a stale update as the real API does."""

    def __init__(self) -> None:
        super().__init__()
        object.__setattr__(self, "objects", {})
        object.__setattr__(self, "calls", [])
        object.__setattr__(self, "fail_on", None)

    objects: dict[tuple[str, str, str], Object]
    calls: list[str]
    fail_on: str | None

    def key(self, item: Object) -> tuple[str, str, str]:
        metadata = item["metadata"]
        return (item["kind"].lower(), metadata["namespace"], metadata["name"])

    def store(self, item: Object) -> None:
        version = int(item["metadata"].get("resourceVersion", 0)) + 1
        item = copy.deepcopy(item)
        item["metadata"]["resourceVersion"] = str(version)
        self.objects[self.key(item)] = item

    def run(
        self, *arguments: str, stdin: str | None = None, timeout: float = 60
    ) -> str:
        verb = arguments[0]
        self.calls.append(" ".join(arguments))
        space = next((a[12:] for a in arguments if a.startswith("--namespace=")), "")
        if stdin is None and verb == "get":
            if arguments[2].startswith("-"):
                found = [v for k, v in self.objects.items() if k[1] == space]
                return json.dumps({"items": found})
            item = self.objects.get((arguments[1], space, arguments[2]))
            return json.dumps(item) if item else ""
        if verb == "delete":
            del self.objects[arguments[1], space, arguments[2]]
            return ""
        assert stdin is not None
        body = json.loads(stdin)
        given = body["items"] if body["kind"] == "List" else [body]
        if verb == "get":
            keys = [self.key(item) for item in given]
            items = [self.objects[key] for key in keys if key in self.objects]
            return json.dumps({"items": items} if len(items) != 1 else items[0])
        if "--dry-run=server" in arguments:
            return stdin
        if verb == self.fail_on:
            raise LabError(f"kubectl {verb}: refused")
        for item in given:
            current = self.objects.get(self.key(item))
            if verb == "create":
                assert current is None
            if verb == "replace":
                assert current is not None
                version = current["metadata"]["resourceVersion"]
                if item["metadata"]["resourceVersion"] != version:
                    raise LabError("kubectl replace: the object has been modified")
            self.store(item)
        return ""


@pytest.fixture
def cluster() -> FakeKubectl:
    fake = FakeKubectl()
    for item in items():
        if item.group == "shop" and item.kind in KINDS:
            fake.store(copy.deepcopy(item.body))
    return fake


@pytest.fixture
def log(cluster: FakeKubectl) -> ChangeLog:
    return ChangeLog(cluster, Role.OPERATOR, now=lambda: NOW)


def replicas(cluster: FakeKubectl, name: str) -> int:
    count: int = cluster.objects["deployment", "shop", name]["spec"]["replicas"]
    return count


def container(cluster: FakeKubectl, name: str) -> dict[str, Any]:
    spec = cluster.objects["deployment", "shop", name]["spec"]["template"]["spec"]
    found: dict[str, Any] = spec["containers"][0]
    return found


def test_scaling_is_done_and_recorded(cluster: FakeKubectl, log: ChangeLog) -> None:
    change = log.scale("payment-provider", 0)
    assert replicas(cluster, "payment-provider") == 0
    assert log.read() == [change]
    TypeAdapter(ChangeId).validate_python(change.id)
    assert change.time == NOW
    assert (change.kind, change.target) == (Kind.CONFIG, "payment-provider")
    assert change.actor_role is Role.OPERATOR
    assert change.summary == "Scale payment-provider from 1 to 0 replicas."
    assert "-  replicas: 1" in change.diff and "+  replicas: 0" in change.diff


def test_a_deploy_changes_the_image_and_the_version(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    change = log.deploy("catalog", "0.1.1")
    box = container(cluster, "catalog")
    assert box["image"] == "registry.shop.internal/shop:0.1.1"
    assert {"name": "SHOP_VERSION", "value": "0.1.1"} in box["env"]
    assert (change.kind, change.target) == (Kind.DEPLOY, "catalog")
    assert "0.1.0" in change.summary and "0.1.1" in change.summary


def test_a_config_change_sets_only_what_was_asked(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    before = copy.deepcopy(container(cluster, "catalog")["env"])
    change = log.config("catalog", {"SHOP_STATEMENT_TIMEOUT_MS": "900"})
    after = container(cluster, "catalog")["env"]
    assert after == [*before, {"name": "SHOP_STATEMENT_TIMEOUT_MS", "value": "900"}]
    assert change.kind is Kind.CONFIG
    assert "SHOP_STATEMENT_TIMEOUT_MS" in change.summary
    log.config("catalog", {"SHOP_STATEMENT_TIMEOUT_MS": "800"})
    assert len(container(cluster, "catalog")["env"]) == len(before) + 1


def test_a_flag_change_edits_the_file_that_the_services_read(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    change = log.flag("payment_fallback", True)
    data = cluster.objects["configmap", "shop", "feature-flags"]["data"]
    assert json.loads(data["flags.json"]) == {"payment_fallback": True}
    assert (change.kind, change.target) == (Kind.FLAG, "payment_fallback")
    assert change.summary == "Turn payment_fallback on."


def test_the_first_install_records_every_part(cluster: FakeKubectl) -> None:
    cluster.objects.clear()
    log = ChangeLog(cluster, Role.CI, now=lambda: NOW)
    wanted = [
        one("Deployment", "cart").body,
        one("ConfigMap", "feature-flags").body,
        one("NetworkPolicy", "cart").body,
    ]
    made = log.install(wanted)
    assert [(change.kind, change.target) for change in made] == [
        (Kind.DEPLOY, "cart"),
        (Kind.CONFIG, "feature-flags"),
        (Kind.CONFIG, "cart"),
    ]
    assert made[0].summary == "Install cart 0.1.0."
    assert ("deployment", "shop", "cart") in cluster.objects


def test_installing_again_records_nothing(cluster: FakeKubectl) -> None:
    log = ChangeLog(cluster, Role.CI, now=lambda: NOW)
    assert log.install([one("Deployment", "cart").body]) == []
    assert log.read() == []


def test_no_record_stays_when_the_change_fails(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    object.__setattr__(cluster, "fail_on", "replace")
    with pytest.raises(LabError, match="refused"):
        log.scale("cart", 2)
    assert log.read() == []
    assert replicas(cluster, "cart") == 1


def test_the_record_is_written_before_the_change(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    """If the tool dies in between, there is a record too many, never one too few."""
    log.scale("cart", 2)
    verbs = [call.split()[0] for call in cluster.calls]
    assert verbs.index("create") < verbs.index("replace")


def test_records_live_outside_the_shop_and_cannot_be_edited(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    log.scale("cart", 2)
    [record] = [v for k, v in cluster.objects.items() if k[1] == "changes"]
    assert record["kind"] == "ConfigMap"
    assert record["immutable"] is True


def test_records_come_back_in_order(cluster: FakeKubectl) -> None:
    times = iter([NOW.replace(minute=40), NOW.replace(minute=10)])
    log = ChangeLog(cluster, Role.OPERATOR, now=lambda: next(times))
    later, earlier = log.scale("cart", 2), log.scale("cart", 3)
    assert log.read() == [earlier, later]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SHOP_DATABASE_URL", "postgresql://a@b/c"),
        ("SHOP_API_TOKEN", "abc"),
        ("SHOP_PASSWORD", PASSWORD),
        ("SHOP_CART_URL", f"http://user:{PASSWORD}@cart:8080"),
        ("PATH", "/bin"),
        ("SHOP_LONG", "x" * 300),
        ("SHOP_LINES", "a\nb"),
        ("SHOP_NAME", "chaos"),
        ("SHOP_VERSION", "9.9.9"),
    ],
)
def test_refuses_a_setting_that_may_not_be_changed_here(
    cluster: FakeKubectl, log: ChangeLog, name: str, value: str
) -> None:
    before = copy.deepcopy(cluster.objects)
    with pytest.raises(ChangeError) as caught:
        log.config("cart", {name: value})
    assert PASSWORD not in str(caught.value)
    assert cluster.objects == before


@pytest.mark.parametrize(
    "line",
    [
        "scale nobody 1",
        "scale cart 6",
        "scale notifier 2",
        "deploy postgres 0.1.1",
        "deploy cart latest;",
        "flag unknown on",
        "config redis SHOP_X=1",
    ],
)
def test_refuses_what_does_not_exist(log: ChangeLog, line: str) -> None:
    with pytest.raises(ChangeError):
        run(parser().parse_args(line.split()), log)
    assert log.read() == []


def test_refuses_a_change_that_changes_nothing(log: ChangeLog) -> None:
    with pytest.raises(ChangeError, match="already"):
        log.scale("cart", 1)


def test_refuses_to_install_a_secret(log: ChangeLog) -> None:
    secret = {
        "kind": "Secret",
        "metadata": {"name": "x", "namespace": "shop"},
        "stringData": {"password": PASSWORD},
    }
    with pytest.raises(ChangeError) as caught:
        log.install([secret])
    assert PASSWORD not in str(caught.value)
    assert log.read() == []


def test_a_secret_that_is_already_there_is_never_recorded(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    """Somebody may have put a password into a plain setting by hand."""
    box = container(cluster, "cart")
    box["env"] += [
        {"name": "SHOP_ADMIN_PASSWORD", "value": PASSWORD},
        {"name": "SHOP_OTHER_URL", "value": f"redis://me:{PASSWORD}@redis:6379"},
    ]
    change = log.config("cart", {"SHOP_CART_TTL_S": "60"})
    assert PASSWORD not in change.model_dump_json()
    assert PASSWORD not in json.dumps(
        [v for k, v in cluster.objects.items() if k[1] == "changes"]
    )


def test_masking_keeps_the_rest_of_the_line() -> None:
    assert masked(f"a: redis://me:{PASSWORD}@redis:6379/0") == (
        "a: redis://***@redis:6379/0"
    )
    assert masked(f"-    password: {PASSWORD}") == "-    password: '***'"
    assert masked("name: SHOP_TOKEN\nvalue: abc") == "name: SHOP_TOKEN\nvalue: '***'"
    assert masked("replicas: 1\nkey: url") == "replicas: 1\nkey: url"


def test_a_long_diff_is_cut_and_says_so(cluster: FakeKubectl) -> None:
    cluster.objects.clear()
    log = ChangeLog(cluster, Role.CI, now=lambda: NOW)
    big = one("ConfigMap", "feature-flags").body
    big = {**big, "data": {f"key{i}": "x" * 50 for i in range(500)}}
    [change] = log.install([big])
    assert len(change.diff) <= MAX_DIFF
    assert re.search(r"\[\d+ more characters\]$", change.diff)


def test_the_command_line_reads_every_kind_of_change() -> None:
    for line in (
        "deploy cart 0.1.1",
        "scale cart 2 --role ci",
        "config cart SHOP_CART_TTL_S=60",
        "flag payment_fallback on",
        "list",
    ):
        assert parser().parse_args(line.split()).command == line.split()[0]


def test_limits_are_changed_and_recorded(cluster: FakeKubectl, log: ChangeLog) -> None:
    change = log.limits("catalog", cpu="80m")
    limits = container(cluster, "catalog")["resources"]["limits"]
    assert limits == {"cpu": "80m", "memory": "192Mi"}
    assert (change.kind, change.target) == (Kind.CONFIG, "catalog")
    assert "+            cpu: 80m" in change.diff
    with pytest.raises(ChangeError):
        log.limits("catalog", cpu="lots")


def test_a_service_can_point_at_another_port(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    change = log.port("payment", 8081)
    [port] = cluster.objects["service", "shop", "payment"]["spec"]["ports"]
    assert port == {"port": 8080, "targetPort": 8081}
    assert (change.kind, change.target) == (Kind.CONFIG, "payment")
    assert "+    targetPort: 8081" in change.diff


def test_a_caller_can_be_taken_out_of_a_policy(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    def callers() -> str:
        policy = cluster.objects["networkpolicy", "shop", "cart"]
        return json.dumps(policy["spec"]["ingress"])

    assert "gateway" in callers() and "checkout" in callers()
    change = log.disconnect("checkout", "cart")
    assert "gateway" in callers() and "checkout" not in callers()
    assert (change.kind, change.target) == (Kind.CONFIG, "cart")
    with pytest.raises(ChangeError, match="isn't allowed anyway"):
        log.disconnect("checkout", "cart")


def test_the_stores_memory_limit_is_changed_in_its_file(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    change = log.store_memory("3000kb", "volatile-lru")
    text = cluster.objects["configmap", "shop", "redis-config"]["data"]["redis.conf"]
    assert "\nmaxmemory 3000kb\n" in text and "maxmemory-policy volatile-lru" in text
    assert "appendfsync always" in text
    assert (change.kind, change.target) == (Kind.CONFIG, "redis")
    assert "-    maxmemory 160mb" in change.diff


def test_a_new_password_is_recorded_without_the_password(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    metadata = {"name": "catalog-database", "namespace": "shop"}
    data = {"url": "b2xk"}
    cluster.store({"kind": "Secret", "metadata": metadata, "data": data})
    change = log.credentials("catalog", f"postgresql://shop_catalog:{PASSWORD}@x/shop")
    secret = cluster.objects["secret", "shop", "catalog-database"]
    assert secret["stringData"] == {
        "url": f"postgresql://shop_catalog:{PASSWORD}@x/shop"
    }
    assert (change.kind, change.target) == (Kind.CONFIG, "catalog")
    assert "+    shop/credentials-version: '2'" in change.diff
    for text in (PASSWORD, "b2xk", "postgresql"):
        assert text not in change.model_dump_json()


def test_a_migration_is_recorded_and_taken_back_if_it_fails(log: ChangeLog) -> None:
    done: list[str] = []
    change = log.migrate("0004_comment", "COMMENT ON TABLE x IS 'y'", done.append)
    assert done == ["COMMENT ON TABLE x IS 'y'"]
    assert (change.kind, change.target) == (Kind.MIGRATION, "postgres")
    assert change.diff == "+COMMENT ON TABLE x IS 'y'"

    def fail(_: str) -> None:
        raise LabError("psql failed")

    with pytest.raises(LabError):
        log.migrate("0005_more", "SELECT 1", fail)
    assert log.read() == [change]


def test_a_deploy_can_change_where_readiness_is_checked(
    cluster: FakeKubectl, log: ChangeLog
) -> None:
    log.deploy("cart", "0.3.1", ready_path="/other")
    probe = container(cluster, "cart")["readinessProbe"]
    assert probe["httpGet"]["path"] == "/other"


def test_an_object_can_be_put_back(cluster: FakeKubectl, log: ChangeLog) -> None:
    before = copy.deepcopy(cluster.objects["deployment", "shop", "catalog"])
    log.deploy("catalog", "0.3.1")
    log.limits("catalog", memory="256Mi")
    change = log.restore(before)
    after = cluster.objects["deployment", "shop", "catalog"]
    assert after["spec"] == before["spec"]
    assert (change.kind, change.target) == (Kind.DEPLOY, "catalog")
