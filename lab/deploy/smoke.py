"""Checks a running lab from the outside, and prints a table of the results (LAB-02).

    make lab-smoke

Every check runs, even if an earlier one failed, so one CI log shows all problems. The
checks change the shop: they place orders, stop the payment provider and restart Redis.
"""

import json
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from shop_words import revealing_words

from changes import NOISE, ChangeLog, Role
from cluster import IMAGE, NAMESPACES, NODE, Lab
from kubectl import HttpClient, LabError

MAX_START_S = 360
MAX_MEMORY_GB = 8.0
MAX_IMAGES_GB = 8.0
GB = 1e9
MIN_SERVICES_IN_TRACE = 4
ALERT = "CheckoutSuccessLow"
PROVIDER = "payment-provider"
COMPONENTS = (
    "gateway", "catalog", "cart", "checkout", "inventory", "payment", "notifier",
    "postgres", "redis", PROVIDER,
)  # fmt: skip
# One metric from each source, and the component that has it.
METRICS = {
    "orders_total": "checkout",
    "http_server_requests_total": "gateway",
    "postgresql_backends": "postgres",
    "redis_memory_used_bytes": "redis",
    "k8s_deployment_available": "cart",
    "k8s_container_ready": "cart",
    "container_cpu_usage_seconds_total": "cart",
    "container_memory_working_set_bytes": "cart",
    "container_cpu_cfs_throttled_periods_total": "cart",
}
# A name that doesn't resolve must not look like a blocked connection.
CONNECT = """
import socket, sys
try:
    address = socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), socket.AF_INET)[0][4]
except OSError:
    print("unknown name")
    sys.exit()
try:
    socket.create_connection(address, timeout=4).close()
    print("open")
except OSError:
    print("blocked")
"""

sleep = time.sleep
clock = time.monotonic


class CheckFailed(Exception):  # noqa: N818  (it reads better this way)
    """A check found something wrong. The message goes into the table."""


@dataclass(frozen=True)
class Check:
    name: str
    run: Callable[[], str]


@dataclass(frozen=True)
class Result:
    name: str
    passed: bool
    detail: str
    seconds: float


def run_checks(checks: Sequence[Check]) -> list[Result]:
    results: list[Result] = []
    for check in checks:
        print(f"{check.name} ...", flush=True)
        begin = clock()
        try:
            passed, detail = True, check.run()
        except (CheckFailed, LabError) as error:
            passed, detail = False, str(error)
        except Exception as error:  # noqa: BLE001  (the other checks still matter)
            traceback.print_exc()
            passed, detail = False, f"{type(error).__name__}: {error}"
        detail = one_line(detail)
        results.append(Result(check.name, passed, detail, clock() - begin))
        print(f"  {'passed' if passed else 'FAILED'}: {detail}", flush=True)
    return results


def one_line(text: str, length: int = 600) -> str:
    text = " ".join(text.split())
    return text if len(text) <= length else f"{text[:length]} ..."


def table(results: Sequence[Result]) -> str:
    rows = ["| Check | Result | Details | Time |", "|---|---|---|---|"]
    for result in results:
        verdict = "passed" if result.passed else "**failed**"
        detail = result.detail.replace("|", "\\|")
        rows.append(
            f"| {result.name} | {verdict} | {detail} | {result.seconds:.0f} s |"
        )
    return "\n".join(rows) + "\n"


def poll[T](seconds: float, read: Callable[[], T], good: Callable[[T], bool]) -> T:
    """Read until the answer is good. A failed read counts as a bad answer."""
    end = clock() + seconds
    while True:
        try:
            answer: T | LabError = read()
        except LabError as error:
            answer = error
        if not isinstance(answer, LabError) and good(answer):
            return answer
        if clock() >= end:
            raise CheckFailed(f"still not right after {seconds:.0f} s: {answer}")
        sleep(2)


def find_words(texts: Mapping[str, str]) -> list[str]:
    return [
        f"{place}: {', '.join(sorted(set(words)))}"
        for place, text in texts.items()
        if (words := revealing_words(text))
    ]


@dataclass
class Memory:
    """Watches how much memory the whole node uses, without its file cache."""

    lab: Lab
    peak: int = 0
    samples: int = 0

    def sample(self) -> None:
        files = ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.stat")
        try:
            text = self.lab.tool(self.lab.docker, "exec", NODE, "cat", *files)
        except LabError:
            return  # The budget check fails if no sample ever works.
        current, *rows = text.splitlines()
        stat = dict(row.split() for row in rows)
        # Kubernetes counts it like this too. The kernel can take that cache back.
        self.peak = max(self.peak, int(current) - int(stat["inactive_file"]))
        self.samples += 1

    @contextmanager
    def watched(self) -> Iterator[None]:
        done = threading.Event()

        def watch() -> None:
            while not done.wait(3):
                self.sample()

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=10)


@dataclass
class Smoke:
    lab: Lab
    order_id: str | None = None
    trace_id: str | None = None
    memory: Memory = field(init=False)

    def __post_init__(self) -> None:
        self.memory = Memory(self.lab)
        self.kubectl = self.lab.kubectl
        self.log = ChangeLog(self.kubectl, Role.CI)

    def checks(self) -> list[Check]:
        return [
            Check("Healthy and under load within 6 minutes", self.start_time),
            Check("Blocked connections are blocked", self.network),
            Check("One order goes through", self.order),
            Check("Its logs are in Loki", self.logs),
            Check("Its trace crosses at least four services", self.trace),
            Check("Metrics from every component are in Prometheus", self.metrics),
            Check("The checkout alert fires and clears", self.provider_outage),
            Check("Pod events are in Loki", self.events),
            Check("No event is lost when Redis restarts", self.redis_restart),
            Check("No revealing word anywhere", self.words),
            Check("At most 8 GB of memory and 8 GB of images", self.budget),
        ]

    # The start

    def start_time(self) -> str:
        ready = json.loads((self.lab.state / "ready.json").read_text(encoding="utf-8"))
        steps = ", ".join(
            f"{name} {time:.0f} s" for name, time in ready["steps"].items()
        )
        detail = f"{ready['seconds']:.0f} s ({steps})"
        if ready["seconds"] > MAX_START_S:
            raise CheckFailed(f"{detail}, but the limit is {MAX_START_S} s")
        return detail

    # The network

    def connect(self, service: str, host: str, port: int) -> str:
        """Try to open a connection from inside a service's own container."""
        return self.kubectl.run(
            "exec", "--namespace=shop", f"deployment/{service}", "--",
            "/app/.venv/bin/python", "-c", CONNECT, host, str(port),
        ).strip()  # fmt: skip

    def network(self) -> str:
        # Postgres and Prometheus are up, so only a policy can stop these.
        allowed = [("catalog", "postgres", 5432)]
        denied = [
            ("cart", "postgres", 5432),
            ("notifier", "gateway", 8080),
            ("gateway", "prometheus.telemetry", 9090),
        ]
        wrong = []
        for service, host, port in [*allowed, *denied]:
            wanted = "open" if (service, host, port) in allowed else "blocked"
            answer = self.connect(service, host, port)
            if answer != wanted:
                wrong.append(f"{service} to {host} is {answer!r}, not {wanted!r}")
        if wrong:
            raise CheckFailed("; ".join(wrong))
        # The network plugin never sees traffic from a pod to its own node.
        node = self.connect("cart", "kubernetes.default", 443)
        names = ", ".join(f"{service} to {host}" for service, host, _ in denied)
        return f"open: catalog to postgres. blocked: {names}. API server: {node}"

    # One order

    def order(self) -> str:
        with self.kubectl.forward("shop", "gateway", 8080) as gateway:
            self.order_id = place_order(gateway)
        return f"order {self.order_id}"

    def logs(self) -> str:
        if self.order_id is None:
            raise CheckFailed("there is no order to look for")
        with self.kubectl.forward("telemetry", "loki", 3100) as loki:
            self.trace_id = trace_of_order(loki, self.order_id)
            query = f'{{service_name=~".+"}} | trace_id="{self.trace_id}"'
            services = poll(
                30,
                lambda: {stream["service_name"] for stream in log_streams(loki, query)},
                lambda found: len(found) > 1,
            )
        return f"trace {self.trace_id} has logs from {', '.join(sorted(services))}"

    def trace(self) -> str:
        if self.trace_id is None:
            raise CheckFailed("there is no trace ID to look for")
        with self.kubectl.forward("telemetry", "jaeger", 16686) as jaeger:
            services = trace_services(jaeger, self.trace_id)
        return f"{len(services)} services: {', '.join(sorted(services))}"

    def metrics(self) -> str:
        with self.kubectl.forward("telemetry", "prometheus", 9090) as prometheus:
            poll(60, lambda: missing_metrics(prometheus), lambda gone: not gone)
        return f"{len(COMPONENTS)} components, and {len(METRICS)} metrics by name"

    # The payment provider

    def scale_provider(self, replicas: int) -> str:
        return self.log.scale(PROVIDER, replicas).id

    def recorded(self, change_id: str) -> bool:
        return any(
            change.id == change_id and change.target == PROVIDER
            for change in self.log.read()
        )

    def checkout_alerts(self) -> int:
        """Count the alerts that fire. It opens a new connection each time."""
        with self.kubectl.forward("telemetry", "prometheus", 9090) as prometheus:
            return firing(prometheus)

    def provider_outage(self) -> str:
        poll(90, self.checkout_alerts, lambda count: count == 0)
        begin = clock()
        stopped = self.scale_provider(0)
        try:
            if not self.recorded(stopped):
                raise CheckFailed(f"the change {stopped} is not in the change log")
            poll(150, self.checkout_alerts, lambda count: count > 0)
            fired = clock() - begin
        finally:
            started = self.scale_provider(1)
        begin = clock()
        poll(300, self.checkout_alerts, lambda count: count == 0)
        if not self.recorded(started):
            raise CheckFailed(f"the change {started} is not in the change log")
        cleared = clock() - begin
        return (
            f"stopped by {stopped}, alert after {fired:.0f} s, cleared"
            f" {cleared:.0f} s after {started}"
        )

    def events(self) -> str:
        query = f'{{service_name="{PROVIDER}"}} | k8s_event_reason!=""'
        with self.kubectl.forward("telemetry", "loki", 3100) as loki:
            reasons = poll(
                30,
                lambda: {s["k8s_event_reason"] for s in log_streams(loki, query)},
                lambda found: bool(found),
            )
        return f"for {PROVIDER}: {', '.join(sorted(reasons))}"

    # Redis

    def placed(self) -> set[str]:
        sql = "SELECT order_id FROM checkout.orders WHERE status = 'placed'"
        text = self.kubectl.run(
            "exec", "--namespace=shop", "deployment/postgres", "--", "psql",
            "--username=postgres", "--dbname=shop", "--no-align", "--tuples-only",
            f"--command={sql}",
        )  # fmt: skip
        return set(text.split())

    def notified(self) -> set[str]:
        text = self.kubectl.run(
            "exec", "--namespace=shop", "deployment/redis", "--", "redis-cli",
            "--scan", "--pattern", "notification:*", "--count", "1000",
        )  # fmt: skip
        return {line.partition(":")[2] for line in text.split()}

    def not_notified(self) -> set[str]:
        # Postgres first. An order placed in between then can't look lost.
        placed = self.placed()
        return placed - self.notified()

    def redis_pod(self) -> str:
        pods = self.kubectl.get(
            "pods", "--namespace=shop", "--selector=app.kubernetes.io/name=redis"
        )
        return ",".join(pod["metadata"]["uid"] for pod in pods["items"])

    def redis_restart(self) -> str:
        before, old_pod = len(self.placed()), self.redis_pod()
        self.kubectl.run(
            "delete", "pod", "--namespace=shop",
            "--selector=app.kubernetes.io/name=redis", "--wait", timeout=90,
        )  # fmt: skip
        self.lab.wait("shop", "Available", "deployment/redis", seconds=90)
        if self.redis_pod() == old_pod:
            raise CheckFailed("the Redis pod is still the same one")

        def try_order() -> str:
            with self.kubectl.forward("shop", "gateway", 8080) as gateway:
                return place_order(gateway)

        new = poll(90, try_order, lambda _: True)
        poll(60, self.notified, lambda found: new in found)
        # Every order that exists now must get its notification, also the ones that
        # were placed while Redis was away.
        orders = self.placed()
        try:
            poll(60, lambda: len(orders - self.notified()), lambda count: count == 0)
        except CheckFailed as error:
            raise CheckFailed(f"orders without a notification, {error}") from None
        return (
            f"{len(orders)} orders, {len(orders) - before} of them since the restart,"
            f" and all have a notification"
        )

    # Words

    def objects(self) -> dict[str, str]:
        """Return every object that can be listed, except Secrets, as text."""
        listed = self.kubectl.run("api-resources", "--verbs=list", "--output=name")
        kinds = [
            name
            for name in listed.split()
            # The second kind of event is the first one again.
            if name not in ("secrets", "events.events.k8s.io")
        ]
        answer = self.kubectl.get(",".join(kinds), "--all-namespaces")
        found = {}
        for item in answer["items"]:
            metadata = item["metadata"]
            if metadata["name"] == "kube-root-ca.crt":
                continue  # A certificate is random text.
            for name in NOISE:
                metadata.pop(name, None)
            place = f"{item['kind']} {metadata.get('namespace', '')}/{metadata['name']}"
            found[place] = json.dumps(item)
        return found

    def pod_logs(self) -> dict[str, str]:
        found = {}
        for pod in self.lab.pods():
            name, namespace = pod["metadata"]["name"], pod["metadata"]["namespace"]
            if namespace in NAMESPACES and pod["status"]["phase"] == "Running":
                found[f"log of {name}"] = self.kubectl.run(
                    "logs", name, f"--namespace={namespace}", "--all-containers"
                )
        return found

    def stored(self) -> dict[str, str]:
        """Return the names and labels in the three telemetry stores."""
        found = {}
        with self.kubectl.forward("telemetry", "prometheus", 9090) as prometheus:
            series = prometheus.get("/api/v1/series", **{"match[]": '{__name__=~".+"}'})
            found["Prometheus"] = json.dumps(series)
        with self.kubectl.forward("telemetry", "loki", 3100) as loki:
            query = '{service_name=~".+"}'
            answer = loki.get("/loki/api/v1/query_range", query=query, limit=5000)
            found["Loki"] = json.dumps(answer["data"]["result"])
        with self.kubectl.forward("telemetry", "jaeger", 16686) as jaeger:
            services = jaeger.get("/api/v3/services")["services"]
            operations = [
                jaeger.get("/api/v3/operations", service=name) for name in services
            ]
            found["Jaeger"] = json.dumps([services, operations])
        return found

    def words(self) -> str:
        texts = {**self.objects(), **self.pod_logs(), **self.stored()}
        if found := find_words(texts):
            raise CheckFailed("; ".join(found))
        size = sum(len(text) for text in texts.values()) / 1e6
        return f"searched {len(texts)} objects, logs and stores, {size:.0f} MB of text"

    # The budget

    def images(self) -> float:
        """Return the size of the node's own files and all images in it, in GB."""
        tool, docker = self.lab.tool, self.lab.docker
        text = tool(
            docker, "exec", NODE, "du", "--summarize", "--one-file-system",
            "--block-size=1", "/", "/var/lib/containerd",
        )  # fmt: skip
        node = sum(int(line.split()[0]) for line in text.splitlines())
        own = tool(docker, "image", "inspect", "--format={{.Size}}", IMAGE)
        return (node + int(own)) / GB

    def budget(self) -> str:
        if not self.memory.samples:
            raise CheckFailed("the memory could not be measured")
        memory, images = self.memory.peak / GB, self.images()
        detail = (
            f"memory at most {memory:.1f} GB in {self.memory.samples} samples,"
            f" images {images:.1f} GB"
        )
        if memory > MAX_MEMORY_GB or images > MAX_IMAGES_GB:
            raise CheckFailed(detail)
        return detail


# These need only an HTTP address, so they can also be tried without a cluster.


def place_order(gateway: HttpClient) -> str:
    """Buy one product as a customer does, and return the order's ID."""
    page = gateway.get("/api/products", q="milk")
    cart = f"/api/carts/{uuid4()}"
    # Popular products may be sold out one day, so take the last one found.
    product = page["items"][-1]["product_id"]
    answer = gateway.request("PUT", f"{cart}/items/{product}", {"quantity": 1})
    if answer.status != 200:
        raise LabError(f"add to cart: {answer.status} {answer.body[:200]!r}")
    answer = gateway.request(
        "POST",
        "/api/orders",
        {"cart_id": cart.rpartition("/")[2], "delivery_note": "Ring the bell"},
        {"Idempotency-Key": uuid4().hex},
    )
    if answer.status != 201:
        raise LabError(f"place an order: {answer.status} {answer.body[:200]!r}")
    order_id = str(answer.json()["order_id"])
    if gateway.get(f"/api/orders/{order_id}")["status"] != "placed":
        raise LabError(f"order {order_id} is not placed")
    return order_id


def log_streams(loki: HttpClient, query: str) -> list[dict[str, str]]:
    answer = loki.get("/loki/api/v1/query_range", query=query, limit=100)
    return [stream["stream"] for stream in answer["data"]["result"]]


def trace_of_order(loki: HttpClient, order_id: str) -> str:
    query = (
        f'{{service_name="checkout"}} | event="order_placed" | order_id="{order_id}"'
    )
    streams = poll(60, lambda: log_streams(loki, query), lambda found: bool(found))
    return streams[0]["trace_id"]


def trace_services(jaeger: HttpClient, trace_id: str) -> set[str]:
    def read() -> set[str]:
        [trace] = jaeger.get(f"/api/traces/{trace_id}")["data"]
        return {process["serviceName"] for process in trace["processes"].values()}

    return poll(60, read, lambda found: len(found) >= MIN_SERVICES_IN_TRACE)


def query(prometheus: HttpClient, expression: str) -> list[dict[str, Any]]:
    answer = prometheus.get("/api/v1/query", query=expression)
    found: list[dict[str, Any]] = answer["data"]["result"]
    return found


def missing_metrics(prometheus: HttpClient) -> list[str]:
    """Return the components without any metric, and the metrics that are not there."""
    rows = query(prometheus, 'count by (service_name) ({service_name!=""})')
    there = {row["metric"]["service_name"] for row in rows}
    gone = [name for name in COMPONENTS if name not in there]
    for metric, component in METRICS.items():
        if not query(prometheus, f'{metric}{{service_name="{component}"}}'):
            gone.append(f"{metric} of {component}")
    return gone


def firing(prometheus: HttpClient) -> int:
    alerts = prometheus.get("/api/v1/alerts")["data"]["alerts"]
    return sum(
        alert["state"] == "firing" and alert["labels"]["alertname"] == ALERT
        for alert in alerts
    )


def main() -> None:
    test = Smoke(Lab())
    if not test.kubectl.kubeconfig.is_file():
        sys.exit("smoke: the lab isn't running. Start it with 'make lab-up'")
    with test.memory.watched():
        results = run_checks(test.checks())
    text = table(results)
    print(f"\n{text}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(f"## The lab's smoke test\n\n{text}")
    failed = sum(not result.passed for result in results)
    if failed:
        sys.exit(f"smoke: {failed} of {len(results)} checks failed")
    print(f"All {len(results)} checks passed.")


if __name__ == "__main__":
    main()
