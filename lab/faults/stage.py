"""Carries out the operations of a plan on the running lab.

What a person would have done goes through the change tool. Everything else happens
beside the cluster, or directly in a store, and no record is made of it.
"""

import base64
import copy
import json
import random
import re
import secrets
import shutil
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from changes import (
    IMAGE,
    SHOP,
    Change,
    ChangeLog,
    Role,
    container,
    described,
    set_variable,
)
from cluster import NAME, NODE, Lab
from kubectl import MANIFESTS, ROOT, LabError, Object
from nightshift_core.components import ComponentId
from nightshift_faults.catalogue import SEARCH_INDEX, Need
from nightshift_faults.operations import (
    BlockNames,
    ClosePath,
    CreateIndex,
    Damage,
    Delay,
    DropConnections,
    EndTransactions,
    ExpireCached,
    HoldRows,
    Migrate,
    MoveEvent,
    Operation,
    Recorded,
    Release,
    Reset,
    Restore,
    RestoreNetwork,
    RotateCredentials,
    Scale,
    SendEvent,
    SetFlag,
    SetLimits,
    SetLoad,
    SetProvider,
    SetServicePort,
    SetStoreMemory,
    SetValues,
)
from nightshift_faults.plan import Load, Plan
from nightshift_faults.releases import PATCHES
from pod_network import Network

STREAM, GROUP, SET_ASIDE = "orders.events", "notifier", "orders.set_aside"
BUILD = ROOT / ".cache" / "lab" / "build"
PACKAGE = Path("lab/services/src/nightshift_shop")
INDEX = f"CREATE INDEX {SEARCH_INDEX} ON catalog.products USING gin (search)"
EXPIRE = (
    "for i, key in ipairs(redis.call('KEYS', 'catalog:*')) do"
    " redis.call('EXPIRE', key, 1 + i % ARGV[1]) end"
)
# Three million old products. Half of them if every search will need the database later:
# with more, it would be too busy to fill the cache again after the fix.
OLD_COPIES, FEWER_COPIES = 1500, 750
# Their names are numbers, so that no search finds them: the shop can't show their IDs.
# Without the index, Postgres still has to look at each one.
OLD_PRODUCTS = """
INSERT INTO catalog.products
  (product_id, name, category, description, price_minor, currency)
SELECT 'Z' || lpad(copy::text, 4, '0') || substr(product_id, 2),
  'item ' || copy || ' size ' || substr(product_id, 2), 'season ' || copy, '-',
  price_minor, currency
FROM catalog.products, generate_series(1, {copies}) AS copy
WHERE product_id LIKE 'P%'
"""
END_OLD = """
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE usename LIKE 'shop\\_%' AND usename <> 'shop_monitor'
  AND xact_start < now() - interval '1 minute'
"""
SHAPES: dict[Damage, Callable[[dict[str, object]], str]] = {
    Damage.CUT: lambda event: json.dumps(event)[:-20],
    Damage.MISSING: lambda event: json.dumps(
        {key: value for key, value in event.items() if key != "total_minor"}
    ),
    Damage.WRONG_TYPE: lambda event: json.dumps({**event, "item_count": "two"}),
}


@dataclass
class Stage:
    lab: Lab
    network: Network = field(init=False)
    versions: dict[Release, str] = field(default_factory=dict)
    originals: dict[ComponentId, list[Object]] = field(default_factory=dict)
    login: dict[ComponentId, str] = field(default_factory=dict)
    background: list[subprocess.Popen[str]] = field(default_factory=list)
    stuck: tuple[str, str] | None = None
    redis_before: tuple[str, str] = ("", "")

    def __post_init__(self) -> None:
        self.kubectl = self.lab.kubectl
        self.network = Network(self)

    # What a local stand-in can replace

    def on_node(self, *command: str) -> str:
        return self.lab.tool(self.lab.docker, "exec", NODE, *command)

    def addresses(self, component: ComponentId) -> list[str]:
        pods = self.kubectl.get(
            "pods", f"--namespace={SHOP}",
            f"--selector=app.kubernetes.io/name={component}",
        )["items"]  # fmt: skip
        return [
            pod["status"]["podIP"]
            for pod in pods
            if pod["status"].get("podIP") and "deletionTimestamp" not in pod["metadata"]
        ]

    def psql_command(self, user: str) -> list[str]:
        return [
            "exec", "--stdin", f"--namespace={SHOP}", "deployment/postgres", "--",
            "psql", f"--username={user}", "--dbname=shop", "--no-align",
            "--tuples-only", "--quiet", "--set=ON_ERROR_STOP=1",
        ]  # fmt: skip

    def psql(self, sql: str, user: str = "postgres") -> str:
        command = self.psql_command(user)
        return self.kubectl.run(*command, stdin=sql, timeout=480)

    def psql_in_background(self, sql: str, user: str) -> None:
        process = subprocess.Popen(  # noqa: S603  (fixed program, no shell)
            self.kubectl.command(*self.psql_command(user)),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert process.stdin is not None  # noqa: S101
        process.stdin.write(sql)
        process.stdin.close()
        self.background.append(process)

    def redis(self, *command: str) -> str:
        return self.kubectl.run(
            "exec", f"--namespace={SHOP}", "deployment/redis", "--", "redis-cli",
            *command,
        ).strip()  # fmt: skip

    def restart(self, component: ComponentId) -> None:
        self.kubectl.run(
            "delete", "pod", f"--namespace={SHOP}", "--wait=false",
            f"--selector=app.kubernetes.io/name={component}",
        )  # fmt: skip

    def build(self, releases: dict[Release, str]) -> None:
        """Build an image for each release, and bring them all to the node."""
        tags = []
        for release, version in releases.items():
            tag = f"{IMAGE}:{version}"
            folder = BUILD / version
            source_files(folder)
            if release.patch:
                PATCHES[release.patch].apply(folder / PACKAGE, release.amount)
            self.lab.tool(
                self.lab.docker, "build", "--provenance=false", f"--tag={tag}",
                f"--file={folder / 'lab/services/Dockerfile'}", str(folder),
            )  # fmt: skip
            shutil.rmtree(folder)
            tags.append(tag)
        if tags:
            kind = str(self.lab.kind)
            self.lab.tool(kind, "load", "docker-image", *tags, f"--name={NAME}")

    def settle(self) -> None:
        """Wait until every deployment runs what it should."""
        for name in (SHOP, "traffic"):
            found = self.kubectl.get("deployments", f"--namespace={name}")["items"]
            for item in found:
                self.kubectl.run(
                    "rollout", "status", f"deployment/{item['metadata']['name']}",
                    f"--namespace={name}", "--timeout=150s", timeout=165,
                )  # fmt: skip
        self.network.replaced(ComponentId)

    # Before the recording

    def rely_on_cache(self) -> None:
        """Take the index away once the cache is full. Nobody notices until it isn't."""
        self.psql(f"DROP INDEX catalog.{SEARCH_INDEX}")

    def prepare(self, plan: Plan) -> None:
        rng = random.Random(plan.seed * 1000 + plan.number)  # noqa: S311
        self.network.check()
        releases = [
            step.operation
            for step in plan.timeline
            if isinstance(step.operation, Release)
        ]
        untried = Release(ComponentId.PAYMENT, "queue-mark")
        if Need.UNTRIED_FALLBACK in plan.needs:
            releases.append(untried)
        self.versions = new_versions(rng, releases)
        self.build({r: v for r, v in self.versions.items() if r.published})
        if plan.old_products:
            # Building the index at the end is much faster than adding each product.
            self.psql(f"DROP INDEX catalog.{SEARCH_INDEX}")
            fewer = Need.HIDDEN_BY_CACHE in plan.needs
            copies = FEWER_COPIES if fewer else OLD_COPIES
            self.psql(OLD_PRODUCTS.format(copies=copies))
            self.psql(INDEX)
        if Need.HIDDEN_BY_CACHE in plan.needs:
            self.set_directly(ComponentId.CATALOG, {"SHOP_CACHE_TTL_S": "43200"})
        self.psql("VACUUM ANALYZE catalog.products")
        if Need.UNTRIED_FALLBACK in plan.needs:
            version = self.versions[untried]
            self.set_directly(ComponentId.PAYMENT, {"SHOP_VERSION": version}, version)
        if Need.SIMPLE_ROLLOUT in plan.needs:
            for cause in plan.causes:
                if Need.SIMPLE_ROLLOUT in cause.needs:
                    self.roll_out_simply(cause.target)
        self.set_visits(plan.load)
        self.settle()
        if plan.distance_ms:
            self.network.set_distance(ComponentId.POSTGRES, plan.distance_ms)
        for component in ComponentId:
            self.originals[component] = self.objects_of(component)
        for component in (ComponentId.CHECKOUT, ComponentId.INVENTORY):
            secret = self.kubectl.find("secret", f"{component}-database", SHOP)
            assert secret is not None  # noqa: S101
            self.login[component] = base64.b64decode(secret["data"]["url"]).decode()
        self.redis_before = (
            self.redis("CONFIG", "GET", "maxmemory").split()[-1],
            self.redis("CONFIG", "GET", "maxmemory-policy").split()[-1],
        )

    def objects_of(self, component: ComponentId) -> list[Object]:
        found = [
            self.kubectl.find(kind, component, SHOP)
            for kind in ("deployment", "service", "networkpolicy")
        ]
        if component is ComponentId.REDIS:
            name = self.log(Role.OPERATOR).store_file()
            found.append(self.kubectl.find("configmap", name, SHOP))
        return [item for item in found if item is not None]

    def change_deployment(
        self, component: ComponentId, edit: Callable[[Object], object]
    ) -> None:
        """Change a deployment without a record."""
        found = self.kubectl.find("deployment", component, SHOP)
        if found is None:
            raise LabError(f"the shop has no {component}")
        item = copy.deepcopy(found)
        edit(item)
        self.kubectl.run("replace", "--filename=-", stdin=json.dumps(item))

    def set_directly(
        self, component: ComponentId, values: dict[str, str], version: str | None = None
    ) -> None:
        def edit(item: Object) -> None:
            for name, value in values.items():
                set_variable(item, name, value)
            if version is not None:
                container(item)["image"] = f"{IMAGE}:{version}"

        self.change_deployment(component, edit)

    def roll_out_simply(self, component: ComponentId) -> None:
        def edit(item: Object) -> None:
            if item["spec"]["strategy"].get("type") != "Recreate":
                rolling = {"maxSurge": 0, "maxUnavailable": 1}
                item["spec"]["strategy"]["rollingUpdate"] = rolling

        self.change_deployment(component, edit)

    def set_visits(self, load: Load) -> None:
        """Give the customers another day. A longer one changes less in the window."""
        folder = MANIFESTS / "traffic"
        traffic = json.loads((folder / "traffic.json").read_text(encoding="utf-8"))
        traffic.update(
            requests_per_second=load.requests_per_second,
            first_hour=load.first_hour,
            seed=load.seed,
            day_minutes=480,
            days=1,
        )
        for item in self.kubectl.render("traffic"):
            if item["kind"] == "ConfigMap":
                item["data"]["traffic.json"] = json.dumps(traffic)
                self.kubectl.apply([item])
        self.kubectl.run("rollout", "restart", "deployment/k6", "--namespace=traffic")

    # During the recording

    def log(self, role: str) -> ChangeLog:
        return ChangeLog(self.kubectl, Role(role))

    def do(self, operation: Operation) -> list[Change]:
        """Carry out one operation, and return the records that it made."""
        if isinstance(operation, Recorded):
            return self.change(operation, self.log(operation.role))
        match operation:
            case Delay(caller, callee, milliseconds, spread):
                self.network.delay(caller, callee, milliseconds, spread)
            case ExpireCached(seconds):
                self.redis("EVAL", EXPIRE, "0", str(seconds))
            case Reset(caller, callee, share):
                self.network.reset(caller, callee, share)
            case BlockNames(service, share):
                self.network.block_names(service, share)
            case DropConnections(service, outgoing):
                self.network.drop_connections(service, outgoing)
            case RestoreNetwork(service):
                self.network.restore(service)
            case SetProvider(response_ms):
                self.set_provider(response_ms)
            case HoldRows(share):
                self.psql_in_background(hold_rows(share), "shop_inventory")
            case EndTransactions():
                self.psql(END_OLD)
            case SendEvent(damage):
                self.send_event(damage)
            case MoveEvent():
                self.move_event()
            case CreateIndex():
                self.psql(INDEX, "shop_owner")
            case SetLoad(factor):
                self.kubectl.run(
                    "scale", "deployment/k6", "--namespace=traffic",
                    f"--replicas={factor}",
                )  # fmt: skip
            case _:
                raise LabError(f"no way to do {type(operation).__name__}")
        return []

    def change(self, operation: Recorded, log: ChangeLog) -> list[Change]:
        match operation:
            case SetValues(service, values):
                return [log.config(service, values)]
            case SetLimits(service, cpu, memory):
                return [log.limits(service, cpu=cpu, memory=memory)]
            case Scale(service, replicas):
                return [log.scale(service, replicas)]
            case SetFlag(flag, value):
                return [log.flag(flag, value)]
            case SetServicePort(service, port):
                return [log.port(service, port)]
            case ClosePath(caller, callee):
                return [log.disconnect(caller, callee)]
            case Migrate(name, statement):
                as_owner = partial(self.psql, user="shop_owner")
                return [log.migrate(name, statement, as_owner)]
            case Release(service) as release:
                version = self.versions[release]
                return [log.deploy(service, version, ready_path=release.ready_path)]
            case SetStoreMemory(share):
                return [self.set_store_memory(log, share)]
            case RotateCredentials(service, valid):
                url = self.login[service]
                if not valid:
                    new = secrets.token_urlsafe(32)
                    url = re.sub(r"(?<=:)[^:@/]+(?=@)", lambda _: new, url)
                made = log.credentials(service, url)
                self.restart(service)
                return [made]
            case Restore(target):
                return self.restore(log, target)
            case _:
                raise LabError(f"no way to do {type(operation).__name__}")

    def set_store_memory(self, log: ChangeLog, share: float) -> Change:
        text = self.redis("INFO", "memory")
        numbers = dict(re.findall(r"(?m)^(used_memory\w*):(\d+)\r?$", text))
        empty = int(numbers["used_memory_startup"])
        size = empty + round((int(numbers["used_memory"]) - empty) * share)
        made = log.store_memory(f"{size // 1024}kb", "volatile-lru")
        self.redis("CONFIG", "SET", "maxmemory-policy", "volatile-lru")
        self.redis("CONFIG", "SET", "maxmemory", str(size // 1024 * 1024))
        return made

    def restore(self, log: ChangeLog, target: ComponentId) -> list[Change]:
        made = []
        for original in self.originals[target]:
            name = original["metadata"]["name"]
            now = self.kubectl.find(original["kind"].lower(), name, SHOP)
            if described(now) != described(original):
                made.append(log.restore(original))
        if target is ComponentId.REDIS:
            size, policy = self.redis_before
            self.redis("CONFIG", "SET", "maxmemory", size)
            self.redis("CONFIG", "SET", "maxmemory-policy", policy)
        return made

    def set_provider(self, response_ms: int | None) -> None:
        # The setting ends at a minute, and nobody waits longer than that anyway.
        value = "120" if response_ms is None else str(min(response_ms, 60_000))
        self.set_directly(ComponentId.PAYMENT_PROVIDER, {"SHOP_RESPONSE_MS": value})

    def send_event(self, damage: Damage) -> None:
        """Repeat the newest order's event in a form that can't be read."""
        answer = self.redis("--json", "XREVRANGE", STREAM, "+", "-", "COUNT", "1")
        fields = json.loads(answer)[0][1]
        values = dict(zip(fields[::2], fields[1::2], strict=True))
        payload = SHAPES[damage](json.loads(values["payload"]))
        self.stuck = (self.redis("XADD", STREAM, "*", "payload", payload), payload)

    def move_event(self) -> None:
        if self.stuck is None:
            raise LabError("no event is stuck")
        message, payload = self.stuck
        self.redis("XADD", SET_ASIDE, "*", "payload", payload)
        self.redis("XACK", STREAM, GROUP, message)
        self.redis("XDEL", STREAM, message)

    def close(self) -> None:
        for process in self.background:
            process.terminate()
            process.wait()
        self.background.clear()


def hold_rows(share: float) -> str:
    return (
        "BEGIN;\nUPDATE inventory.stock SET available = available"
        f" WHERE abs(hashtext(product_id)) % 100 < {round(share * 100)};\n"  # noqa: S608
        "SELECT pg_sleep(7200);\n"
    )


def new_version(rng: random.Random) -> str:
    return f"0.{rng.randint(2, 9)}.{rng.randint(0, 40)}"


def new_versions(rng: random.Random, releases: Iterable[Release]) -> dict[Release, str]:
    """Pick version numbers that say nothing about what is inside."""
    found: dict[Release, str] = {}
    for release in releases:
        version = new_version(rng)
        while version in found.values():
            version = new_version(rng)
        found[release] = version
    return found


def source_files(folder: Path) -> None:
    """Copy what the shop's image is built from, so that it can be changed."""
    shutil.rmtree(folder, ignore_errors=True)
    for name in ("pyproject.toml", "uv.lock"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, folder / name)
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / "lab/services", folder / "lab/services", ignore=ignored)
