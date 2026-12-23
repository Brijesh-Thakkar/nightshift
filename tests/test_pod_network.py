"""The commands that slow down and cut the pods' traffic on the cluster's node.

tc and iptables need root, so these tests only read the commands. CI runs them.
"""

import json

import pytest

from kubectl import LabError
from nightshift_core.components import ComponentId as C
from pod_network import CHAIN, Network

ADDRESSES = {
    C.CHECKOUT: ["10.244.0.5"],
    C.PAYMENT: ["10.244.0.6"],
    C.POSTGRES: ["10.244.0.7"],
    C.CATALOG: ["10.244.0.8", "10.244.0.9"],
}


class FakeNode:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.shaped: set[str] = set()
        self.broken = ""

    def addresses(self, component: C) -> list[str]:
        return ADDRESSES[component]

    def on_node(self, *command: str) -> str:
        text = " ".join(command)
        if self.broken and self.broken in text:
            raise LabError("Error: Specified qdisc kind is unknown.")
        if text.startswith("ip -json route get"):
            return json.dumps([{"dst": command[-1], "dev": f"veth{command[-1][-1]}"}])
        if text.startswith("tc qdisc show"):
            return "qdisc prio 1: root" if command[-1] in self.shaped else "noqueue"
        self.commands.append(text)
        device = command[command.index("dev") + 1] if "dev" in command else ""
        if " root " in f"{text} ":
            (self.shaped.discard if "del" in command else self.shaped.add)(device)
        return ""

    def take(self) -> list[str]:
        found, self.commands = self.commands, []
        return found


@pytest.fixture
def node() -> FakeNode:
    return FakeNode()


@pytest.fixture
def network(node: FakeNode) -> Network:
    return Network(node, sleep=lambda _: None)


def test_only_requests_of_one_caller_are_slow(node: FakeNode, network: Network) -> None:
    network.delay(C.CHECKOUT, C.PAYMENT, 900)
    commands = node.take()
    assert commands[0].startswith("tc qdisc add dev veth6 root handle 1: prio bands 3")
    assert commands[0].endswith(" ".join(["0"] * 16))
    assert "parent 1:2" in commands[1] and "netem delay 900ms" in commands[1]
    assert "match ip src 10.244.0.5 match ip dport 8080" in commands[2]
    assert commands[2].endswith("flowid 1:2")
    network.restore(C.PAYMENT)
    assert node.take() == ["tc qdisc del dev veth6 root"]


def test_a_delay_can_differ_from_packet_to_packet(
    node: FakeNode, network: Network
) -> None:
    network.delay(C.CHECKOUT, C.PAYMENT, 180, spread=60)
    delays = {c.split("netem ")[1] for c in node.take() if "netem" in c}
    assert delays == {"delay 180ms 60ms limit 5000"}
    network.restore(C.PAYMENT)
    network.delay(C.CHECKOUT, C.PAYMENT, 180)
    delays = {c.split("netem ")[1] for c in node.take() if "netem" in c}
    assert delays == {"delay 180ms limit 5000"}


def test_the_databases_distance_adds_up_and_stays(
    node: FakeNode, network: Network
) -> None:
    network.set_distance(C.POSTGRES, 10)
    node.take()
    network.delay(C.CHECKOUT, C.POSTGRES, 200)
    delays = [c.split("netem ")[1] for c in node.take() if "netem" in c]
    assert delays == ["delay 210ms limit 5000", "delay 10ms limit 5000"]
    network.restore(C.POSTGRES)
    delays = [c.split("netem ")[1] for c in node.take() if "netem" in c]
    assert delays == ["delay 10ms limit 5000"]


def test_every_pod_of_a_component_is_reached(node: FakeNode, network: Network) -> None:
    network.delay(None, C.CATALOG, 150)
    assert {c.split(" dev ")[1].split()[0] for c in node.take()} == {"veth8", "veth9"}


def test_a_share_of_the_requests_is_reset(node: FakeNode, network: Network) -> None:
    network.reset(C.CHECKOUT, C.PAYMENT, 0.25)
    flush, rule = node.take()
    assert flush == f"iptables -F {CHAIN}"
    assert "-s 10.244.0.5 -d 10.244.0.6 -p tcp --dport 8080" in rule
    assert "--probability 0.250" in rule and rule.endswith("--reject-with tcp-reset")
    network.restore(C.PAYMENT)
    assert node.take() == [f"iptables -F {CHAIN}"]


def test_names_are_dropped_over_both_protocols(
    node: FakeNode, network: Network
) -> None:
    network.block_names(C.PAYMENT, 1.0)
    rules = node.take()[1:]
    assert [rule.split(" -p ")[1] for rule in rules] == [
        "udp --dport 53 -j DROP", "tcp --dport 53 -j DROP",
    ]  # fmt: skip


@pytest.mark.parametrize("outgoing", [True, False])
def test_dropping_connections_leaves_no_rule_behind(
    node: FakeNode, network: Network, outgoing: bool
) -> None:
    network.drop_connections(C.CHECKOUT, outgoing)
    commands = node.take()
    added = [c.split(f"-I {CHAIN} 1 ")[1] for c in commands if " -I " in c]
    removed = [c.split(f"-D {CHAIN} ")[1] for c in commands if " -D " in c]
    assert added == removed and added
    assert all("ESTABLISHED" in rule for rule in added)


def test_a_missing_kernel_module_is_named(node: FakeNode, network: Network) -> None:
    node.broken = "netem"
    with pytest.raises(LabError, match="sch_netem.*linux-modules-extra"):
        network.check()
