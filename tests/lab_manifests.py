"""Reads the lab's manifests without kubectl, for the tests.

CI renders them with the real `kubectl kustomize`. This reader supports only what the
manifests use: resource files, and config maps that are generated from files.
"""

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "lab" / "deploy"
MANIFESTS = DEPLOY / "manifests"
WORKLOADS = ("Deployment", "Job")
CLUSTER_WIDE = ("Namespace", "ClusterRole", "ClusterRoleBinding")
SUPPORTED = {"apiVersion", "kind", "namespace", "resources", "configMapGenerator"}


@dataclass(frozen=True)
class Item:
    """One Kubernetes object, and the folder that it came from."""

    group: str
    body: dict[str, Any]

    @property
    def kind(self) -> str:
        return str(self.body["kind"])

    @property
    def name(self) -> str:
        return str(self.body["metadata"]["name"])

    @property
    def pod(self) -> dict[str, Any]:
        found: dict[str, Any] = self.body["spec"]["template"]
        return found

    @property
    def containers(self) -> list[dict[str, Any]]:
        spec = self.pod["spec"]
        return [*spec.get("initContainers", []), *spec["containers"]]

    def __str__(self) -> str:
        return f"{self.group}/{self.kind}/{self.name}"


@cache
def items() -> tuple[Item, ...]:
    found: list[Item] = []
    for path in sorted(MANIFESTS.glob("*/kustomization.yaml")):
        settings = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert set(settings) <= SUPPORTED, f"{path}: teach lab_manifests.py first"
        for name in settings["resources"]:
            text = (path.parent / name).read_text(encoding="utf-8")
            for body in yaml.safe_load_all(text):
                if settings.get("namespace") and body["kind"] not in CLUSTER_WIDE:
                    # Kustomize replaces a namespace that the object already has.
                    body["metadata"]["namespace"] = settings["namespace"]
                found.append(Item(path.parent.name, body))
        for generated in settings.get("configMapGenerator", []):
            data = {}
            for entry in generated["files"]:
                key, _, source = entry.rpartition("=")
                file = path.parent / source
                data[key or file.name] = file.read_text(encoding="utf-8")
            metadata = {"name": generated["name"], "namespace": settings["namespace"]}
            body = {"kind": "ConfigMap", "metadata": metadata, "data": data}
            found.append(Item(path.parent.name, body))
    assert found, "there are no manifests"
    return tuple(found)


def of_kind(*kinds: str) -> list[Item]:
    return [item for item in items() if item.kind in kinds]


def workloads() -> list[Item]:
    return of_kind(*WORKLOADS)


def one(kind: str, name: str) -> Item:
    [found] = [item for item in of_kind(kind) if item.name == name]
    return found
