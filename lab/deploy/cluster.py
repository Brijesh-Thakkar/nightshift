"""Starts, shows and stops the temporary cluster (LAB-02).

    python lab/deploy/cluster.py up | status | diagnose | down

It needs Docker. GitHub Actions is where it runs. A laptop should work too, but nobody
has tried that yet.
"""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from changes import ChangeLog, Role
from kubectl import ROOT, STATE, Kubectl, LabError, Object, as_list

NAME = "shop"
NODE = f"{NAME}-control-plane"
IMAGE = "registry.shop.internal/shop:0.1.0"
NAMESPACES = ("shop", "telemetry", "traffic", "changes")
STORES = ("postgres", "redis")
SETUP_JOB = "database-setup"
MIN_REQUESTS_PER_SECOND = 5.0
RATE = 'sum(rate(http_server_requests_total{service_name="gateway"}[30s]))'
LOG_LINES = 60


def new_secrets() -> list[Object]:
    """Make random passwords. They exist only in this cluster and are never printed."""
    names = ("admin", "owner", "catalog", "checkout", "inventory", "monitor")
    passwords = {name: secrets.token_urlsafe(32) for name in names}

    def secret(namespace: str, name: str, data: dict[str, str]) -> Object:
        return {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": namespace},
            "stringData": data,
        }

    def database(name: str, role: str) -> Object:
        login = f"shop_{role}:{passwords[role]}"
        url = f"postgresql://{login}@postgres:5432/shop?sslmode=disable"
        return secret("shop", f"{name}-database", {"url": url})

    return [
        secret("shop", "postgres-passwords", passwords),
        secret("telemetry", "postgres-monitor", {"password": passwords["monitor"]}),
        database("setup", "owner"),
        *(database(name, name) for name in ("catalog", "checkout", "inventory")),
    ]


def unhealthy(pod: Object) -> bool:
    status = pod["status"]
    if status["phase"] == "Succeeded":
        return False
    boxes = status.get("containerStatuses", [])
    return not boxes or any(not box["ready"] or box["restartCount"] for box in boxes)


@contextmanager
def plain_output() -> Iterator[None]:
    """Stop GitHub from reading orders in the logs that are printed here."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        yield
        return
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        yield
    finally:
        print(f"\n::{token}::", flush=True)


@dataclass
class Lab:
    docker: str = "docker"
    kind: Path = ROOT / ".tools" / "bin" / "kind"
    kubectl: Kubectl = field(default_factory=Kubectl)
    state: Path = STATE

    def tool(self, *command: str, timeout: float = 300) -> str:
        """Run docker or kind. A failure shows the end of the output."""
        what = " ".join([Path(command[0]).name, *command[1:3]])
        try:
            result = subprocess.run(  # noqa: S603  (fixed programs, no shell)
                command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            raise LabError(
                f"{command[0]} is missing. Install Docker and run 'make bootstrap-lab'"
            ) from None
        except subprocess.TimeoutExpired:
            raise LabError(f"{what}: not done within {timeout:g} s") from None
        if result.returncode != 0:
            raise LabError(f"{what} failed:\n{result.stdout.strip()[-6000:]}")
        return result.stdout

    def build_image(self) -> None:
        # Without the extra attestation, the image is a single one that kind can load.
        self.tool(
            self.docker, "build", "--provenance=false",
            "--file=lab/services/Dockerfile", f"--tag={IMAGE}", ".",
        )  # fmt: skip

    def create_cluster(self) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        kubeconfig = f"--kubeconfig={self.kubectl.kubeconfig}"
        there = self.tool(str(self.kind), "get", "clusters").split()
        if NAME in there:
            self.tool(
                str(self.kind), "export", "kubeconfig", f"--name={NAME}", kubeconfig
            )
        else:
            self.tool(
                str(self.kind), "create", "cluster",
                "--config=lab/deploy/kind.yaml", kubeconfig, "--wait=120s",
            )  # fmt: skip
        self.kubectl.program.parent.mkdir(parents=True, exist_ok=True)
        self.tool(
            self.docker, "cp", f"{NODE}:/usr/bin/kubectl", str(self.kubectl.program)
        )

    def create_secrets(self) -> None:
        """Create the passwords once. The database keeps the first ones it gets."""
        wanted = new_secrets()
        first = wanted[0]["metadata"]
        if self.kubectl.find("secret", first["name"], first["namespace"]):
            return
        self.kubectl.run("create", "--filename=-", stdin=json.dumps(as_list(wanted)))

    def wait(self, namespace: str, condition: str, *what: str, seconds: int) -> None:
        self.kubectl.run(
            "wait", f"--namespace={namespace}", f"--for=condition={condition}",
            f"--timeout={seconds}s", *what, timeout=seconds + 15,
        )  # fmt: skip

    def up(self, started_at: float) -> None:
        times: dict[str, float] = {}

        def step(name: str, *actions: Callable[[], object]) -> None:
            begin = time.monotonic()
            print(f"{name} ...", flush=True)
            with ThreadPoolExecutor() as pool:
                for future in [pool.submit(action) for action in actions]:
                    future.result()
            times[name] = round(time.monotonic() - begin, 1)
            print(f"{name}: {times[name]:.0f} s", flush=True)

        log = ChangeLog(self.kubectl, Role.CI if "CI" in os.environ else Role.OPERATOR)
        step("Image and cluster", self.build_image, self.create_cluster)
        load = [str(self.kind), "load", "docker-image", IMAGE, f"--name={NAME}"]
        step("Load the image", lambda: self.tool(*load))

        self.kubectl.apply(self.kubectl.render("namespaces"))
        self.create_secrets()
        shop = self.kubectl.render("shop")
        services = [item for item in shop if is_service(item)]
        job = [item for item in shop if item["kind"] == "Job"]
        base = [item for item in shop if item not in services and item not in job]
        self.kubectl.apply(self.kubectl.render("telemetry"))
        log.install(base)
        stores = [f"deployment/{name}" for name in STORES]
        step(
            "Postgres and Redis",
            lambda: self.wait("shop", "Available", *stores, seconds=150),
        )
        log.install(job)
        step(
            "Tables and products",
            lambda: self.wait("shop", "Complete", f"job/{SETUP_JOB}", seconds=120),
        )
        log.install(services)
        everything = ("deployment", "--all")
        step(
            "Services",
            lambda: self.wait("shop", "Available", *everything, seconds=150),
        )
        step(
            "Telemetry",
            lambda: self.wait("telemetry", "Available", *everything, seconds=150),
        )
        self.kubectl.apply(self.kubectl.render("traffic"))
        step("Load", self.wait_for_load)

        seconds = round(time.time() - started_at, 1)
        ready = {"seconds": seconds, "steps": times}
        (self.state / "ready.json").write_text(json.dumps(ready), encoding="utf-8")
        print(f"The shop is healthy and under load after {seconds:.0f} s.")

    def wait_for_load(self, seconds: float = 120) -> float:
        """Wait until Prometheus sees customers. This proves the whole path."""
        rate = 0.0
        end = time.monotonic() + seconds
        with self.kubectl.forward("telemetry", "prometheus", 9090) as prometheus:
            while time.monotonic() < end:
                answer = prometheus.get("/api/v1/query", query=RATE)["data"]["result"]
                rate = float(answer[0]["value"][1]) if answer else 0.0
                if rate >= MIN_REQUESTS_PER_SECOND:
                    return rate
                time.sleep(2)
        raise LabError(
            f"Prometheus sees {rate:.1f} requests a second at the gateway after"
            f" {seconds:.0f} s. At least {MIN_REQUESTS_PER_SECOND:.0f} were expected"
        )

    def pods(self) -> list[Object]:
        found: list[Object] = self.kubectl.get("pods", "--all-namespaces")["items"]
        return found

    def status(self) -> None:
        print(self.kubectl.run("get", "pods", "--all-namespaces", "--output=wide"))
        with self.kubectl.forward("telemetry", "prometheus", 9090) as prometheus:
            for alert in prometheus.get("/api/v1/alerts")["data"]["alerts"]:
                labels = alert["labels"]
                name = f"{labels['alertname']} ({labels['severity']})"
                print(f"alert: {name} is {alert['state']}")
            answer = prometheus.get("/api/v1/query", query=RATE)["data"]["result"]
            print(f"gateway: {float(answer[0]['value'][1]) if answer else 0:.1f} rps")

    def diagnose(self) -> None:
        """Print what is needed to find a problem. No part can stop the others."""

        def show(title: str, read: Callable[[], str], lines: int = 400) -> None:
            print(f"\n===== {title}")
            try:
                print("\n".join(read().splitlines()[-lines:]) or "(empty)")
            except LabError as error:
                print(f"(not available: {error})")

        run = self.kubectl.run
        with plain_output():
            show("Docker", lambda: self.tool(self.docker, "ps", "--all"))
            if not self.kubectl.kubeconfig.is_file():
                print("\nThere is no cluster, so there is nothing else to show.")
                return
            show("Node", lambda: self.tool(self.docker, "exec", NODE, "df", "-h", "/"))
            every = "--all-namespaces"
            show("Pods", lambda: run("get", "pods", every, "--output=wide"))
            show(
                "Events",
                lambda: run("get", "events", every, "--sort-by=.lastTimestamp"),
                lines=80,
            )
            try:
                pods = self.pods()
            except LabError:
                pods = []
            for pod in filter(unhealthy, pods):
                name = pod["metadata"]["name"]
                where = f"--namespace={pod['metadata']['namespace']}"
                show(
                    f"Describe {name}",
                    lambda name=name, where=where: run("describe", "pod", name, where),  # type: ignore[misc]
                    lines=45,
                )
                for flags in (["--previous"], []):
                    logs = ["logs", name, where, "--all-containers", "--prefix"]
                    logs += [f"--tail={LOG_LINES}", *flags]
                    title = f"Logs of {name}{' before its restart' if flags else ''}"
                    show(title, lambda logs=logs: run(*logs))  # type: ignore[misc]
            # The Collector stays healthy when a source refuses it, and only logs that.
            for pod in pods:
                name, namespace = pod["metadata"]["name"], pod["metadata"]["namespace"]
                if namespace == "telemetry" and not unhealthy(pod):
                    logs = ["logs", name, f"--namespace={namespace}"]
                    logs += ["--all-containers", f"--tail={LOG_LINES}"]
                    show(f"Logs of {name}", lambda logs=logs: run(*logs))  # type: ignore[misc]

    def down(self) -> None:
        self.tool(str(self.kind), "delete", "cluster", f"--name={NAME}")
        shutil.rmtree(self.state, ignore_errors=True)
        self.state.mkdir(parents=True, exist_ok=True)


def is_service(item: Object) -> bool:
    """Tell whether this is a Deployment of one of the shop's own services."""
    if item["kind"] != "Deployment":
        return False
    boxes: Sequence[Object] = item["spec"]["template"]["spec"]["containers"]
    return any(box["image"] == IMAGE for box in boxes)


def main() -> None:
    parser = argparse.ArgumentParser(prog="cluster.py")
    parser.add_argument("command", choices=("up", "status", "diagnose", "down"))
    command = parser.parse_args().command
    lab = Lab()
    try:
        if command == "up":
            # The workflow sets this in its first step, so that installing counts too.
            lab.up(float(os.environ.get("LAB_STARTED_AT") or time.time()))
        else:
            {"status": lab.status, "diagnose": lab.diagnose, "down": lab.down}[
                command
            ]()
    except LabError as error:
        sys.exit(f"cluster: {error}")


if __name__ == "__main__":
    main()
