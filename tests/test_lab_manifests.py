"""Rules that every manifest of the lab must follow (LAB-02, LAB-13, SEC-21 to 23)."""

import re
from decimal import Decimal
from typing import Any

import pytest
import yaml
from lab_manifests import DEPLOY, MANIFESTS, Item, items, of_kind, one, workloads
from shop_words import revealing_words

from nightshift_core.components import ComponentId
from nightshift_shop.services.cart import CartSettings
from nightshift_shop.services.catalog import CatalogSettings
from nightshift_shop.services.checkout import CheckoutSettings
from nightshift_shop.services.gateway import GatewaySettings
from nightshift_shop.services.inventory import InventorySettings
from nightshift_shop.services.payment import PaymentSettings
from nightshift_shop.settings import ServiceSettings

COMPONENTS = {str(item) for item in ComponentId}
STORES = {"postgres", "redis"}
NAMESPACES = {"shop", "telemetry", "traffic", "changes"}
# The only image that is built here. No registry has it, so it has no digest to pin.
OWN_IMAGE = re.compile(r"registry\.shop\.internal/shop:[0-9]+\.[0-9]+\.[0-9]+")
PINNED = re.compile(r"[a-z0-9.-]+\.[a-z]+/[a-z0-9/_-]+:[\w.-]+@sha256:[0-9a-f]{64}")
# Everything else that uses memory: Kubernetes itself, and the node.
SYSTEM_MEMORY_MB = 1536
UNITS = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024}


def megabytes(text: str) -> float:
    return float(text[:-2]) * UNITS[text[-2:]]


def cpus(text: str) -> Decimal:
    return Decimal(text[:-1]) / 1000 if text.endswith("m") else Decimal(text)


def names(found: list[Item]) -> list[str]:
    return [str(item) for item in found]


def test_every_kustomization_lists_all_files_beside_it() -> None:
    """A file that nobody lists would silently not be deployed."""
    for folder in MANIFESTS.iterdir():
        settings = yaml.safe_load((folder / "kustomization.yaml").read_text())
        used = {*settings["resources"]}
        for generated in settings.get("configMapGenerator", []):
            used |= {entry.rpartition("=")[2] for entry in generated["files"]}
        there = {
            str(path.relative_to(folder))
            for path in folder.rglob("*")
            if path.is_file()
        }
        assert there - used == {"kustomization.yaml"}, folder.name


def test_all_namespaces_enforce_the_restricted_standard() -> None:
    found = of_kind("Namespace")
    assert {item.name for item in found} == NAMESPACES
    for item in found:
        for mode in ("enforce", "warn"):
            label = f"pod-security.kubernetes.io/{mode}"
            assert item.body["metadata"]["labels"][label] == "restricted", item


def test_every_object_has_a_known_namespace() -> None:
    cluster_wide = {"Namespace", "ClusterRole", "ClusterRoleBinding"}
    for item in items():
        if item.kind not in cluster_wide:
            assert item.body["metadata"]["namespace"] in NAMESPACES, item


def test_no_object_asks_for_another_namespace_than_its_folder() -> None:
    """Kustomize would replace it without a word, as it once did with a Role."""
    for path in MANIFESTS.glob("*/kustomization.yaml"):
        settings = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name in settings["resources"]:
            for body in yaml.safe_load_all((path.parent / name).read_text("utf-8")):
                wanted = body["metadata"].get("namespace")
                if settings.get("namespace") and wanted:
                    assert wanted == settings["namespace"], f"{path.parent.name}/{name}"


# What each receiver reads. The receivers' READMEs and source code say so. If one of
# these can't be listed, k8s_cluster sends nothing at all.
RECEIVER_READS = {
    "k8s_events": {"": {"events"}},
    "k8s_cluster": {
        "": {"pods", "replicationcontrollers", "resourcequotas", "services"},
        "apps": {"daemonsets", "deployments", "replicasets", "statefulsets"},
        "batch": {"cronjobs", "jobs"},
        "autoscaling": {"horizontalpodautoscalers"},
    },
}


@pytest.mark.parametrize("receiver", RECEIVER_READS)
def test_the_collector_may_read_the_namespaces_it_watches(receiver: str) -> None:
    config = yaml.safe_load(
        (MANIFESTS / "telemetry/config/collector.yaml").read_text(encoding="utf-8")
    )
    pod = one("Deployment", "otel-collector")
    account = {
        "kind": "ServiceAccount",
        "name": pod.pod["spec"]["serviceAccountName"],
        "namespace": pod.body["metadata"]["namespace"],
    }
    for namespace in config["receivers"][receiver]["namespaces"]:
        roles = {
            item.body["roleRef"]["name"]
            for item in of_kind("RoleBinding")
            if item.body["metadata"]["namespace"] == namespace
            and account in item.body["subjects"]
        }
        allowed = {
            (group, resource)
            for item in of_kind("Role")
            if item.name in roles and item.body["metadata"]["namespace"] == namespace
            for rule in item.body["rules"]
            if {"get", "list", "watch"} <= set(rule["verbs"])
            for group in rule["apiGroups"]
            for resource in rule["resources"]
        }
        wanted = {
            (group, resource)
            for group, resources in RECEIVER_READS[receiver].items()
            for resource in resources
        }
        assert wanted <= allowed, f"{receiver} in {namespace}"


def test_the_shop_has_one_deployment_for_each_component() -> None:
    found = [item for item in of_kind("Deployment") if item.group == "shop"]
    assert sorted(item.name for item in found) == sorted(COMPONENTS)
    for item in found:
        # Telemetry takes a component's name from its container and its pod.
        assert [box["name"] for box in item.containers] == [item.name]
        labels = item.pod["metadata"]["labels"]
        assert labels == {"app.kubernetes.io/name": item.name}
        assert item.body["spec"]["selector"]["matchLabels"] == labels


@pytest.mark.parametrize("item", workloads(), ids=str)
def test_pods_run_with_the_fewest_rights(item: Item) -> None:
    spec = item.pod["spec"]
    security = spec["securityContext"]
    assert security["runAsNonRoot"] is True
    assert security["runAsUser"] > 0 and security["runAsGroup"] > 0
    assert security["seccompProfile"] == {"type": "RuntimeDefault"}
    # Without this, every Service name turns into variables such as REDIS_PORT.
    assert spec["enableServiceLinks"] is False
    for key in ("hostNetwork", "hostPID", "hostIPC"):
        assert key not in spec
    for container in item.containers:
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "readOnlyRootFilesystem": True,
        }, container["name"]
    for volume in spec.get("volumes", []):
        assert set(volume) - {"name"} <= {
            "configMap", "emptyDir", "persistentVolumeClaim",
        }  # fmt: skip


def test_only_the_collector_gets_a_service_account_token() -> None:
    with_token = [
        item.name
        for item in workloads()
        if item.pod["spec"]["automountServiceAccountToken"] is not False
    ]
    assert with_token == ["otel-collector"]


def test_the_collector_can_only_read() -> None:
    for item in of_kind("Role", "ClusterRole"):
        for rule in item.body["rules"]:
            assert set(rule["verbs"]) <= {"get", "list", "watch"}, item
            assert "*" not in rule["resources"] + rule["apiGroups"]
            for resource in rule["resources"]:
                # nodes/proxy would allow running commands in any pod.
                assert resource not in ("secrets", "nodes/proxy", "pods/exec"), item


@pytest.mark.parametrize("item", workloads(), ids=str)
def test_images_are_pinned(item: Item) -> None:
    for container in item.containers:
        image = container["image"]
        assert PINNED.fullmatch(image) or OWN_IMAGE.fullmatch(image), image
        assert container["imagePullPolicy"] == "IfNotPresent"


def test_one_digest_for_each_image() -> None:
    images = {box["image"] for item in workloads() for box in item.containers}
    assert len({image.partition(":")[0] for image in images}) == len(images)


def test_the_node_image_is_pinned() -> None:
    settings = yaml.safe_load((DEPLOY / "kind.yaml").read_text(encoding="utf-8"))
    [node] = settings["nodes"]
    assert re.fullmatch(r"kindest/node:v[\d.]+@sha256:[0-9a-f]{64}", node["image"])


@pytest.mark.parametrize("item", workloads(), ids=str)
def test_every_container_has_requests_and_limits(item: Item) -> None:
    for container in item.containers:
        wanted, limits = (container["resources"][key] for key in ("requests", "limits"))
        assert 0 < cpus(wanted["cpu"]) <= cpus(limits["cpu"])
        assert 0 < megabytes(wanted["memory"]) <= megabytes(limits["memory"])


def test_all_limits_together_fit_the_budget() -> None:
    """If every pod used its whole limit, the lab would still fit in 8 GB (LAB-02)."""
    pods = [item for item in workloads() if item.kind == "Deployment"]
    memory = sum(
        megabytes(box["resources"]["limits"]["memory"])
        for item in pods
        for box in item.containers
    )
    assert memory + SYSTEM_MEMORY_MB <= 8 * 1000**3 / 1024**2
    requested = sum(
        cpus(box["resources"]["requests"]["cpu"])
        for item in pods
        for box in item.containers
    )
    # The runner has 4 CPUs, and Kubernetes itself asks for almost one.
    assert requested <= Decimal("2.5")


def test_volumes_on_the_node_have_a_size_limit() -> None:
    for item in workloads():
        for volume in item.pod["spec"].get("volumes", []):
            if "emptyDir" in volume:
                assert "sizeLimit" in volume["emptyDir"], item


def test_no_manifest_holds_a_password() -> None:
    assert not of_kind("Secret")
    for item in workloads():
        for container in item.containers:
            for entry in container.get("env", []):
                assert not re.search(r"//[^/@]+:[^/@]+@", entry.get("value", "")), item
                if re.search(r"PASSWORD|DATABASE_URL|SECRET|TOKEN", entry["name"]):
                    assert set(entry["valueFrom"]) == {"secretKeyRef"}, item


def test_no_word_reveals_an_incident() -> None:
    """Everything in this folder reaches the cluster (LAB-13)."""
    files = [path for path in MANIFESTS.rglob("*") if path.is_file()]
    assert files
    for path in [*files, DEPLOY / "kind.yaml"]:
        name = str(path.relative_to(DEPLOY))
        assert not revealing_words(name), name
        assert not revealing_words(path.read_text(encoding="utf-8")), name


# Network policies


def policies(namespace: str) -> dict[str, dict[str, Any]]:
    return {
        item.name: item.body["spec"]
        for item in of_kind("NetworkPolicy")
        if item.body["metadata"]["namespace"] == namespace
    }


def test_every_namespace_denies_all_traffic_by_default() -> None:
    for namespace in NAMESPACES:
        assert policies(namespace)["default-deny"] == {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
        }, namespace


type Edge = tuple[str, str, int]


def edges(direction: str) -> set[Edge]:
    """Return (from, to, port) for each allowed connection between two of our pods."""
    found: set[Edge] = set()
    peers = "from" if direction == "ingress" else "to"
    for item in of_kind("NetworkPolicy"):
        spec = item.body["spec"]
        here = item.body["metadata"]["namespace"]
        this = spec["podSelector"].get("matchLabels", {}).get("app.kubernetes.io/name")
        for rule in spec.get(direction, []):
            for peer in rule.get(peers, []):
                there = (
                    peer.get("namespaceSelector", {})
                    .get("matchLabels", {})
                    .get("kubernetes.io/metadata.name", here)
                )
                if there == "kube-system":
                    continue
                labels = peer["podSelector"]["matchLabels"]
                pair = [
                    f"{here}/{this}",
                    f"{there}/{labels['app.kubernetes.io/name']}",
                ]
                if direction == "ingress":
                    pair.reverse()
                for port in rule["ports"]:
                    found.add((pair[0], pair[1], port["port"]))
    return found


def test_both_ends_allow_exactly_the_same_connections() -> None:
    """A path that only one end allows is blocked, and hard to notice."""
    assert edges("egress") == edges("ingress")


def test_the_shop_reaches_only_what_the_prd_lists() -> None:
    """PRD section 5.1, plus Redis for the events and for the queued payments."""
    needs = {
        "gateway": {"catalog", "cart", "checkout"},
        "catalog": {"postgres", "redis"},
        "cart": {"redis"},
        "checkout": {"cart", "inventory", "payment", "postgres", "redis"},
        "inventory": {"postgres"},
        "payment": {"payment-provider", "redis"},
        "notifier": {"redis"},
        "payment-provider": set(),
        "postgres": set(),
        "redis": set(),
        "database-setup": {"postgres"},
    }
    found: dict[str, set[str]] = {name: set() for name in needs}
    for source, target, _ in edges("egress"):
        if source.startswith("shop/") and target.startswith("shop/"):
            found[source.partition("/")[2]].add(target.partition("/")[2])
    assert found == needs


def test_only_the_load_may_enter_the_shop() -> None:
    outside = {
        (source, target)
        for source, target, _ in edges("ingress")
        if target.startswith("shop/") and not source.startswith("shop/")
    }
    assert outside == {
        ("traffic/k6", "shop/gateway"),
        ("telemetry/otel-collector", "shop/postgres"),
        ("telemetry/otel-collector", "shop/redis"),
    }


# How the shop is set up


def environment(item: Item) -> dict[str, Any]:
    [container] = item.containers
    return {
        entry["name"]: entry.get("value", entry.get("valueFrom"))
        for entry in container["env"]
    }


@pytest.mark.parametrize("name", sorted(COMPONENTS - STORES))
def test_each_service_reports_its_component_id(name: str) -> None:
    item = one("Deployment", name)
    [container] = item.containers
    assert container["args"] == [name]
    values = environment(item)
    image_version = container["image"].rpartition(":")[2]
    assert values["SHOP_VERSION"] == image_version
    assert values["OTEL_EXPORTER_OTLP_ENDPOINT"] == (
        "http://otel-collector.telemetry:4318"
    )
    # Two pods of one service would overwrite each other's numbers without this.
    assert values["OTEL_RESOURCE_ATTRIBUTES"] == (
        "service.instance.id=$(POD_NAME),k8s.pod.name=$(POD_NAME)"
    )
    order = [entry["name"] for entry in container["env"]]
    assert order.index("POD_NAME") < order.index("OTEL_RESOURCE_ATTRIBUTES")


def test_every_address_names_an_existing_service_and_port() -> None:
    ports = {
        (item.body["metadata"]["namespace"], item.name): {
            port["port"] for port in item.body["spec"]["ports"]
        }
        for item in of_kind("Service")
    }
    found = 0
    for item in workloads():
        for container in item.containers:
            for entry in container.get("env", []):
                match = re.fullmatch(
                    r"\w+://([a-z-]+)(?:\.([a-z]+))?:(\d+)(?:/\d+)?",
                    entry.get("value", ""),
                )
                if match:
                    space = match[2] or item.body["metadata"]["namespace"]
                    assert int(match[3]) in ports[space, match[1]], entry
                    found += 1
    assert found > 15


def test_services_point_at_existing_pods() -> None:
    pods = {
        (item.body["metadata"]["namespace"], item.name): item for item in workloads()
    }
    for service in of_kind("Service"):
        spec = service.body["spec"]
        target = pods[
            service.body["metadata"]["namespace"],
            spec["selector"]["app.kubernetes.io/name"],
        ]
        open_ports = {
            port["containerPort"]
            for container in target.containers
            for port in container.get("ports", [])
        }
        for port in spec["ports"]:
            assert port["targetPort"] in open_ports, service


def test_data_survives_a_restart_of_its_store() -> None:
    for name in STORES:
        item = one("Deployment", name)
        claims = [
            volume["persistentVolumeClaim"]["claimName"]
            for volume in item.pod["spec"]["volumes"]
            if "persistentVolumeClaim" in volume
        ]
        assert claims == [f"{name}-data"]
        assert one("PersistentVolumeClaim", f"{name}-data")
        # Two pods must never use the same files.
        assert item.body["spec"]["strategy"] == {"type": "Recreate"}


def test_redis_writes_each_event_to_disk_before_it_answers() -> None:
    config = (MANIFESTS / "shop" / "redis.conf").read_text(encoding="utf-8")
    settings = dict(
        line.split(None, 1) for line in config.splitlines() if line[:1] > "#"
    )
    assert settings["appendonly"] == "yes"
    assert settings["appendfsync"] == "always"
    # Any other policy could throw an order event away when memory is full.
    assert settings["maxmemory-policy"] == "noeviction"
    [container] = one("Deployment", "redis").containers
    limit = megabytes(container["resources"]["limits"]["memory"])
    assert float(settings["maxmemory"].removesuffix("mb")) <= limit * 0.75


def test_only_one_notifier_runs() -> None:
    spec = one("Deployment", "notifier").body["spec"]
    assert spec["replicas"] == 1
    assert spec["strategy"] == {"type": "Recreate"}


def test_settings_that_are_often_changed_have_a_visible_value() -> None:
    """Then a change shows the old value too. It must equal the shop's default."""
    found = 0
    kinds: tuple[tuple[str, type[ServiceSettings]], ...] = (("catalog", CatalogSettings), ("checkout", CheckoutSettings),
                       ("inventory", InventorySettings), ("payment", PaymentSettings),
                       ("gateway", GatewaySettings), ("cart", CartSettings))  # fmt: skip
    for name, kind in kinds:
        [box] = one("Deployment", name).containers
        for entry in box["env"]:
            field = kind.model_fields.get(entry["name"].removeprefix("SHOP_").lower())
            number = entry.get("value", "").replace(".", "", 1).isdecimal()
            if field and number and entry["name"] != "SHOP_METRIC_INTERVAL_S":
                assert float(entry["value"]) == float(field.default), entry["name"]
                found += 1
    assert found >= 15
