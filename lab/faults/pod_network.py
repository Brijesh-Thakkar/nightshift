"""Slows down, resets and drops traffic between the shop's pods (LAB-13).

Everything happens on the cluster's node, which is a container on the machine that runs
this. No object in the cluster shows it, as with a real network problem. The rules use
the addresses of pods, so they have to be set again when a pod is replaced.
"""

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from kubectl import LabError
from nightshift_core.components import ComponentId

PORTS = {ComponentId.POSTGRES: 5432, ComponentId.REDIS: 6379}
WEB = 8080
# Kept connections are reset for this long. An unused one is closed after 5 seconds.
DROP_S = 6
MAX_BANDS = 16
CHAIN = "SHOP-EDGE"
QUEUE = "5000"  # Packets that wait. The default of 1000 could lose some.


class Node(Protocol):
    """What this module needs from the cluster."""

    def on_node(self, *command: str) -> str: ...

    def addresses(self, component: ComponentId) -> list[str]: ...


def port_of(component: ComponentId) -> int:
    return PORTS.get(component, WEB)


@dataclass
class Network:
    node: Node
    sleep: Callable[[float], None] = time.sleep
    # Milliseconds for each callee, by caller. None stands for everybody.
    delays: dict[ComponentId, dict[ComponentId | None, int]] = field(
        default_factory=dict
    )
    # How much a delay differs from packet to packet, to both sides.
    spreads: dict[ComponentId, int] = field(default_factory=dict)
    # The rest of an iptables command for each component, without its chain.
    rules: dict[ComponentId, list[list[str]]] = field(default_factory=dict)
    # The database's normal distance. It stays when a problem is taken away.
    distance: dict[ComponentId, int] = field(default_factory=dict)

    def check(self) -> None:
        """Fail early and clearly if the kernel can't do this."""
        try:
            self.node.on_node("tc", "qdisc", "replace", "dev", "lo", "root",
                              "netem", "delay", "1ms")  # fmt: skip
            self.node.on_node("tc", "qdisc", "del", "dev", "lo", "root")
        except LabError as error:
            raise LabError(
                "the kernel module sch_netem is missing. On Ubuntu it is in the package"
                f" linux-modules-extra: {error}"
            ) from None
        self.node.on_node("iptables", "-N", CHAIN)
        self.node.on_node("iptables", "-I", "FORWARD", "1", "-j", CHAIN)

    def set_distance(self, callee: ComponentId, milliseconds: int) -> None:
        self.distance[callee] = milliseconds
        self.shape(callee)

    def delay(
        self,
        caller: ComponentId | None,
        callee: ComponentId,
        milliseconds: int,
        spread: int = 0,
    ) -> None:
        self.spreads[callee] = spread
        self.delays.setdefault(callee, {})[caller] = milliseconds
        self.shape(callee)

    def reset(self, caller: ComponentId, callee: ComponentId, share: float) -> None:
        """Answer a share of the packets that carry a request with a reset."""
        self.rules[callee] = [
            ["-s", source, "-d", target, "-p", "tcp", "--dport", str(port_of(callee)),
             "--tcp-flags", "PSH", "PSH", *chance(share), *RESET]
            for source in self.node.addresses(caller)
            for target in self.node.addresses(callee)
        ]  # fmt: skip
        self.apply_rules()

    def block_names(self, service: ComponentId, share: float) -> None:
        self.rules[service] = [
            [
                "-s",
                source,
                "-p",
                protocol,
                "--dport",
                "53",
                *chance(share),
                "-j",
                "DROP",
            ]
            for source in self.node.addresses(service)
            for protocol in ("udp", "tcp")
        ]
        self.apply_rules()

    def drop_connections(self, service: ComponentId, outgoing: bool) -> None:
        """End the open connections. New ones work again after a few seconds."""
        if outgoing:
            ends = [
                ["-s", address, "-p", "tcp", "--dport", str(port)]
                for address in self.node.addresses(service)
                for port in (WEB, *PORTS.values())
            ]
        else:
            ends = [
                ["-d", address, "-p", "tcp", "--dport", str(port_of(service))]
                for address in self.node.addresses(service)
            ]
        established = ["-m", "conntrack", "--ctstate", "ESTABLISHED"]
        rules = [[*end, *established, *RESET] for end in ends]
        for rule in rules:
            self.node.on_node("iptables", "-I", CHAIN, "1", *rule)
        self.sleep(DROP_S)
        for rule in rules:
            self.node.on_node("iptables", "-D", CHAIN, *rule)

    def restore(self, component: ComponentId) -> None:
        self.spreads.pop(component, None)
        if self.delays.pop(component, None) is not None:
            self.shape(component)
        if self.rules.pop(component, None) is not None:
            self.apply_rules()

    def apply_rules(self) -> None:
        self.node.on_node("iptables", "-F", CHAIN)
        for rules in self.rules.values():
            for rule in rules:
                self.node.on_node("iptables", "-A", CHAIN, *rule)

    def shape(self, callee: ComponentId) -> None:
        """Delay requests on their way into the callee's pods, by who sent them."""
        base = self.distance.get(callee, 0)
        wanted = self.delays.get(callee, {})
        spread = [f"{ms}ms"] if (ms := self.spreads.get(callee, 0)) else []
        everybody = base + wanted.get(None, 0)
        queues = [
            (address, everybody + milliseconds)
            for caller, milliseconds in wanted.items()
            if caller is not None
            for address in self.node.addresses(caller)
        ]
        if everybody:
            queues.append(("0.0.0.0/0", everybody))
        # Three bands at least, and the first is for everything that isn't delayed.
        bands = max(3, len(queues) + 1)
        if bands > MAX_BANDS:
            raise LabError(f"too many different delays for {callee}")
        for address in self.node.addresses(callee):
            device = self.device(address)
            qdisc = ("tc", "qdisc")
            if "prio 1:" in self.node.on_node(*qdisc, "show", "dev", device):
                self.node.on_node(*qdisc, "del", "dev", device, "root")
            if not queues:
                continue
            self.node.on_node(
                *qdisc, "add", "dev", device, "root", "handle", "1:", "prio",
                "bands", str(bands), "priomap", *["0"] * 16,
            )  # fmt: skip
            for band, (source, milliseconds) in enumerate(queues, start=2):
                parent = f"1:{band:x}"
                self.node.on_node(
                    *qdisc, "add", "dev", device, "parent", parent, "handle",
                    f"{band + 14:x}:", "netem", "delay", f"{milliseconds}ms",
                    *spread, "limit", QUEUE,
                )  # fmt: skip
                self.node.on_node(
                    "tc", "filter", "add", "dev", device, "parent", "1:",
                    "protocol", "ip", "prio", str(band), "u32",
                    "match", "ip", "src", source,
                    "match", "ip", "dport", str(port_of(callee)), "0xffff",
                    "flowid", parent,
                )  # fmt: skip

    def device(self, address: str) -> str:
        """Find the node's end of the cable to a pod."""
        text = self.node.on_node("ip", "-json", "route", "get", address)
        return str(json.loads(text)[0]["dev"])

    def replaced(self, components: Iterable[ComponentId]) -> None:
        """Set the delays again for new pods, because their cables are new."""
        for component in components:
            if component in self.delays or component in self.distance:
                self.shape(component)


RESET = ("-j", "REJECT", "--reject-with", "tcp-reset")


def chance(share: float) -> tuple[str, ...]:
    if share >= 1:
        return ()
    return ("-m", "statistic", "--mode", "random", "--probability", f"{share:.3f}")
