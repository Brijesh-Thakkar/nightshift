"""Every type of problem can be caused and fixed again, on a stand-in for the cluster.

The stand-in keeps the real manifests in memory. What it can't show is whether the
problem hurts. Only a recording in CI does.
"""

import base64
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from lab_manifests import items
from shop_words import revealing_words
from test_lab_changes import FakeKubectl

from changes import Change
from cluster import Lab
from kubectl import Object
from nightshift_core.components import ComponentId as C
from nightshift_faults.catalogue import TYPES, Cause, Need
from nightshift_faults.operations import (
    Damage,
    ExpireCached,
    Recorded,
    Release,
    SendEvent,
    SetLoad,
    SetProvider,
)
from nightshift_faults.plan import Plan, Split, make_plan, slots
from nightshift_faults.releases import PATCHES
from nightshift_shop.schemas import OrderPlaced
from stage import SHAPES, Stage, source_files

LOGIN = "postgresql://shop_{}:first-password@postgres:5432/shop?sslmode=disable"
EVENT = {
    "order_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
    "item_count": 2,
    "total_minor": 9900,
}


class Cluster(FakeKubectl):
    """Also knows the few commands that change something without a whole object."""

    def run(
        self, *arguments: str, stdin: str | None = None, timeout: float = 60
    ) -> str:
        if arguments[0] == "kustomize":
            folder = Path(arguments[-1]).name
            found = [copy.deepcopy(i.body) for i in items() if i.group == folder]
            return json.dumps(found)
        if arguments[0] in ("rollout", "scale"):
            self.calls.append(" ".join(arguments))
            return ""
        return super().run(*arguments, stdin=stdin, timeout=timeout)

    def render(self, folder: str) -> list[Object]:
        found: list[Object] = json.loads(self.run("kustomize", folder))
        return found


class TestStage(Stage):
    __test__ = False

    def __post_init__(self) -> None:
        super().__post_init__()
        self.network.sleep = lambda _: None
        self.node: list[str] = []
        self.sql: list[tuple[str, str]] = []
        self.store: list[str] = []
        self.built: dict[Release, str] = {}
        self.restarted: list[C] = []

    def on_node(self, *command: str) -> str:
        if command[0] == "ip":
            return json.dumps([{"dev": f"veth-{command[-1]}"}])
        self.node.append(" ".join(command))
        return "qdisc prio 1: root" if "show" in command else ""

    def addresses(self, component: C) -> list[str]:
        return [f"10.244.0.{list(C).index(component) + 2}"]

    def psql(self, sql: str, user: str = "postgres") -> str:
        self.sql.append((user, sql))
        return ""

    def psql_in_background(self, sql: str, user: str) -> None:
        self.sql.append((user, sql))

    def redis(self, *command: str) -> str:
        self.store.append(" ".join(command))
        match command:
            case ("INFO", "memory"):
                return "used_memory:11000000\r\nused_memory_startup:1000000\r\n"
            case ("CONFIG", "GET", name):
                size = str(160 * 1024 * 1024)
                return f"{name}\n{'noeviction' if 'policy' in name else size}"
            case ("--json", "XREVRANGE", *_):
                return json.dumps([["1-0", ["payload", json.dumps(EVENT)]]])
            case ("XADD", *_):
                return "1766570000000-0"
        return "OK"

    def restart(self, component: C) -> None:
        self.restarted.append(component)

    def build(self, releases: dict[Release, str]) -> None:
        self.built = releases


@pytest.fixture
def cluster() -> Cluster:
    fake = Cluster()
    for item in items():
        if item.group in ("shop", "traffic"):
            fake.store(copy.deepcopy(item.body))
    for name in ("catalog", "checkout", "inventory"):
        url = base64.b64encode(LOGIN.format(name).encode()).decode()
        metadata = {"name": f"{name}-database", "namespace": "shop"}
        fake.store({"kind": "Secret", "metadata": metadata, "data": {"url": url}})
    return fake


@pytest.fixture
def stage(cluster: Cluster) -> TestStage:
    return TestStage(Lab(kubectl=cluster))


def plan_for(cause: Cause) -> Plan:
    number = list(TYPES).index(cause.fault_id)
    plan = make_plan(Split.PILOT, 1, number)
    timeline = tuple(
        replace(plan.timeline[0], operation=operation)
        for level in cause.levels
        for operation in level
    )
    return replace(plan, causes=(cause,), timeline=timeline, needs=cause.needs)


def shop_objects(cluster: Cluster) -> dict[str, Object]:
    kinds = ("deployment", "service", "networkpolicy", "configmap")
    found = {
        "/".join(key): copy.deepcopy(item)
        for key, item in cluster.objects.items()
        if key[1] == "shop" and key[0] in kinds
    }
    for item in found.values():
        del item["metadata"]["resourceVersion"]
    return found


CASES = [
    item.cause(target, severity, gradual=item.gradual)
    for item in TYPES.values()
    for target in item.targets
    for severity in (0.0, 1.0)
]


@pytest.mark.parametrize(
    "cause", CASES, ids=lambda c: f"{c.fault_id}-{c.target}-{c.severity}"
)
def test_every_type_can_be_caused_and_fixed(
    cause: Cause, cluster: Cluster, stage: TestStage
) -> None:
    stage.prepare(plan_for(cause))
    before = shop_objects(cluster)
    records: list[Change] = []
    for level in cause.levels:
        for operation in level:
            made = stage.do(operation)
            assert bool(made) == isinstance(operation, Recorded)
            records += made
    for record in records:
        assert not revealing_words(record.model_dump_json())
    if not records and cause.target is not C.PAYMENT_PROVIDER:
        assert shop_objects(cluster) == before, "nothing in the cluster shows it"
    for operation in cause.fix:
        stage.do(operation)
    after = shop_objects(cluster)
    if cause.fault_id == "F24":  # The fix is another way around the provider.
        return
    assert after == before
    assert not stage.network.rules and not stage.network.delays


def test_a_wrong_password_never_reaches_a_record(
    cluster: Cluster, stage: TestStage
) -> None:
    cause = TYPES["F09"].cause(C.CHECKOUT, 0.5, False)
    stage.prepare(plan_for(cause))
    [record] = stage.do(cause.levels[0][0])
    secret = cluster.objects["secret", "shop", "checkout-database"]["stringData"]["url"]
    assert secret.startswith("postgresql://shop_checkout:")
    assert "first-password" not in secret
    assert "postgresql" not in record.model_dump_json()
    assert stage.restarted == [C.CHECKOUT]
    stage.do(cause.fix[0])
    secret = cluster.objects["secret", "shop", "checkout-database"]["stringData"]["url"]
    assert secret == LOGIN.format("checkout")


def test_only_published_versions_are_built(stage: TestStage) -> None:
    cause = TYPES["F22"].cause(C.PAYMENT, 0.5, False)
    stage.prepare(plan_for(cause))
    assert not stage.built
    [record] = stage.do(cause.levels[0][0])
    assert record.summary.startswith("Deploy payment 0.")


def test_what_a_problem_needs_is_set_up_without_a_record(
    cluster: Cluster, stage: TestStage
) -> None:
    for fault_id, target in (("F12", C.PAYMENT), ("F20", C.CATALOG)):
        plan = plan_for(TYPES[fault_id].cause(target, 0.5, False))
        stage.prepare(replace(plan, old_products=True, distance_ms=12))
    statements = " ".join(sql for _, sql in stage.sql)
    assert "INSERT INTO catalog.products" in statements
    assert "DROP INDEX catalog.products_search_idx" in statements
    assert any("netem delay 12ms" in command for command in stage.node)
    image = cluster.objects["deployment", "shop", "payment"]
    assert "shop:0.1.0" not in json.dumps(image["spec"])
    assert not [key for key in cluster.objects if key[1] == "changes"]


def test_a_simple_rollout_leaves_a_gap(cluster: Cluster, stage: TestStage) -> None:
    cause = TYPES["F21"].cause(C.PAYMENT, 0.5, False)
    assert Need.SIMPLE_ROLLOUT in cause.needs
    stage.prepare(plan_for(cause))
    strategy = cluster.objects["deployment", "shop", "payment"]["spec"]["strategy"]
    assert strategy["rollingUpdate"] == {"maxSurge": 0, "maxUnavailable": 1}


@pytest.mark.parametrize("damage", list(Damage))
def test_a_damaged_event_really_cannot_be_read(
    damage: Damage, stage: TestStage
) -> None:
    whole = {**EVENT, "type": "order_placed", "currency": "INR", "payment": "paid"}
    OrderPlaced.model_validate_json(json.dumps(whole))
    with pytest.raises(ValueError):
        OrderPlaced.model_validate_json(SHAPES[damage](whole))
    stage.do(SendEvent(damage))
    assert stage.stuck is not None


def test_the_load_and_the_provider_leave_no_record(
    cluster: Cluster, stage: TestStage
) -> None:
    assert stage.do(SetLoad(4)) == [] and stage.do(SetProvider(90_000)) == []
    assert "scale deployment/k6 --namespace=traffic --replicas=4" in cluster.calls
    provider = json.dumps(cluster.objects["deployment", "shop", "payment-provider"])
    assert '{"name": "SHOP_RESPONSE_MS", "value": "60000"}' in provider


def test_everything_else_in_a_plan_can_be_carried_out(
    cluster: Cluster, stage: TestStage
) -> None:
    """The harmless changes and the disturbances, each on a fresh cluster."""
    objects = copy.deepcopy(cluster.objects)
    done: set[tuple[type, str]] = set()
    for number in range(len(slots(Split.DEV))):
        plan = make_plan(Split.DEV, 1, number)
        used = [step for step in plan.timeline if step.operation in plan.harmless]
        kinds = {(type(s.operation), getattr(s.operation, "service", "")) for s in used}
        if kinds <= done:
            continue
        done |= kinds
        cluster.objects.clear()
        cluster.objects.update(copy.deepcopy(objects))
        stage.prepare(plan)
        for step in used:
            [record] = stage.do(step.operation)
            assert not revealing_words(record.model_dump_json())
    assert len(done) > 15


@pytest.mark.parametrize("name", PATCHES)
def test_an_image_is_built_from_the_patched_files(name: str, tmp_path: Path) -> None:
    source_files(tmp_path)
    PATCHES[name].apply(tmp_path / "lab/services/src/nightshift_shop", 5)
    assert (tmp_path / "uv.lock").is_file()
    assert (tmp_path / "lab/services/Dockerfile.dockerignore").is_file()


def test_only_the_catalogs_old_entries_run_out(
    cluster: Cluster, stage: TestStage
) -> None:
    """Carts and the stream of orders live in the same Redis."""
    assert stage.do(ExpireCached(45)) == []
    [command] = [line for line in stage.store if line.startswith("EVAL")]
    assert "'catalog:*'" in command and command.endswith(" 0 45")
