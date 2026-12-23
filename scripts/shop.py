"""Run the whole shop locally: Postgres, a Redis stand-in and eight processes.

`make shop` uses it, and so does the end-to-end test. The Redis stand-in is fakeredis,
because no Redis server package exists for this Python version.
"""

import json
import random
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import httpx
from dev_api import HOST, report_leftovers, stop_on_signals
from fakeredis import TcpFakeServer
from local_postgres import STOP_SIGNALS, clean_environment, local_postgres
from shop_database import create_shop_database

SERVICES = (
    "gateway",
    "catalog",
    "cart",
    "checkout",
    "inventory",
    "payment",
    "notifier",
    "payment-provider",
)
FIRST_PORT = 8100
PORT_RANGE = range(20_000, 30_000)
DATABASE = "shop"
START_TIMEOUT_S = 40.0
# A little longer than the services give themselves.
STOP_TIMEOUT_S = 15.0


@dataclass
class Shop:
    folder: Path
    redis_port: int
    ports: dict[str, int]
    processes: dict[str, subprocess.Popen[bytes]] = field(default_factory=dict)

    def url(self, name: str) -> str:
        return f"http://{HOST}:{self.ports[name]}"

    @property
    def flags_file(self) -> Path:
        return self.folder / "flags.json"

    def ended(self) -> list[str]:
        return [name for name, p in self.processes.items() if p.poll() is not None]

    def exit_codes(self) -> dict[str, int | None]:
        return {name: process.poll() for name, process in self.processes.items()}

    def memory_mb(self) -> dict[str, float]:
        """Return the resident memory of each process."""
        found = {}
        for name, process in self.processes.items():
            status = Path(f"/proc/{process.pid}/status").read_text(encoding="utf-8")
            [line] = [x for x in status.splitlines() if x.startswith("VmRSS:")]
            found[name] = int(line.split()[1]) / 1024
        return found


@contextmanager
def signals_deferred() -> Iterator[None]:
    """Handle a stop signal only afterwards, so a new process is always recorded.

    A signal mask would not do. The new process would inherit it and never stop, and
    another thread could still receive the signal.
    """
    waiting: list[int] = []
    previous = {
        number: signal.signal(number, lambda number, _: waiting.append(number))
        for number in STOP_SIGNALS
    }
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if waiting:
            signal.raise_signal(waiting[0])


def free_ports(count: int) -> list[int]:
    """Find free ports below the range that Linux uses for outgoing connections.

    One from that range could be taken again before the service listens on it.
    """
    found: list[int] = []
    for port in random.sample(PORT_RANGE, len(PORT_RANGE)):
        with socket.socket() as probe:
            if probe.connect_ex((HOST, port)) != 0:
                found.append(port)
        if len(found) == count:
            return found
    raise RuntimeError("no free ports")


@contextmanager
def redis_stand_in() -> Iterator[int]:
    server = TcpFakeServer((HOST, 0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def environment(shop: Shop, database_url: str | None) -> dict[str, str]:
    values = {
        name: value
        for name, value in clean_environment().items()
        if not name.startswith(("SHOP_", "OTEL_"))
    }
    if database_url is not None:
        values["SHOP_DATABASE_URL"] = database_url
    return {
        **values,
        "SHOP_REDIS_URL": f"redis://{HOST}:{shop.redis_port}/0",
        "SHOP_FLAGS_FILE": str(shop.flags_file),
        "SHOP_CATALOG_URL": shop.url("catalog"),
        "SHOP_CART_URL": shop.url("cart"),
        "SHOP_CHECKOUT_URL": shop.url("checkout"),
        "SHOP_INVENTORY_URL": shop.url("inventory"),
        "SHOP_PAYMENT_URL": shop.url("payment"),
        "SHOP_PROVIDER_URL": shop.url("payment-provider"),
    }


@contextmanager
def running_shop(
    *,
    first_port: int | None = None,
    output: BinaryIO | None = None,
    otlp_endpoint: str | None = None,
    settings: Mapping[str, str] | None = None,
) -> Iterator[Shop]:
    """Start everything, wait until it is ready, and always stop it again."""
    ports = (
        free_ports(len(SERVICES))
        if first_port is None
        else list(range(first_port, first_port + len(SERVICES)))
    )
    with local_postgres() as postgres, redis_stand_in() as redis_port:
        create_shop_database(postgres, DATABASE)
        shop = Shop(
            postgres.folder, redis_port, dict(zip(SERVICES, ports, strict=True))
        )
        shop.flags_file.write_text(json.dumps({"payment_fallback": False}))
        more = dict(settings or {})
        if otlp_endpoint is not None:
            more["OTEL_EXPORTER_OTLP_ENDPOINT"] = otlp_endpoint
        try:
            for name in SERVICES:
                # Only these three have a role, and each gets only its own.
                stores = name in ("catalog", "checkout", "inventory")
                url = postgres.url(f"shop_{name}", DATABASE) if stores else None
                values = {**environment(shop, url), **more}
                values["SHOP_PORT"] = str(shop.ports[name])
                with signals_deferred():
                    shop.processes[name] = start(name, values, output)
            wait_until_ready(shop)
            yield shop
        finally:
            stop(shop)


def start(
    name: str, values: dict[str, str], output: BinaryIO | None
) -> subprocess.Popen[bytes]:
    # A new session keeps Ctrl+C away from the service, so this code stops it.
    return subprocess.Popen(  # noqa: S603  (this Python, no shell)
        [sys.executable, "-m", "nightshift_shop", name],
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT if output is not None else None,
        start_new_session=True,
        env=values,
    )


def wait_until_ready(shop: Shop) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    # Asking for /ready too early would log a warning, so /live is asked first.
    waiting = [(name, path) for path in ("/live", "/ready") for name in SERVICES]
    with httpx.Client(trust_env=False, timeout=2) as client:
        while waiting:
            name, path = waiting[0]
            if ended := shop.ended():
                raise RuntimeError(f"stopped while starting: {', '.join(ended)}")
            if time.monotonic() > deadline:
                raise RuntimeError(f"{name} did not become ready")
            try:
                ready = client.get(shop.url(name) + path).status_code == 200
            except httpx.TransportError:
                ready = False
            if ready:
                waiting.pop(0)
            else:
                time.sleep(0.05)


def stop(shop: Shop) -> None:
    """Ask every process to stop, and force the ones that don't."""
    for process in shop.processes.values():
        process.terminate()
    deadline = time.monotonic() + STOP_TIMEOUT_S
    for process in shop.processes.values():
        try:
            process.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> None:
    stop_on_signals()
    report_leftovers()
    with running_shop(first_port=FIRST_PORT) as shop:
        print(f"Shop on {shop.url('gateway')}/api/products.", flush=True)
        print(f"Feature flags: {shop.flags_file}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        while not (ended := shop.ended()):
            time.sleep(0.2)
        raise SystemExit(f"Stopped by itself: {', '.join(ended)}")


if __name__ == "__main__":
    main()
