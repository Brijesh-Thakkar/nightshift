"""The change tool: makes a change to the running shop, and records it (LAB-04).

    make lab-change ARGS="scale payment-provider 0"

Every deploy, config change and flag change goes through here. The records are config
maps in the `changes` namespace. They don't depend on anything in the shop, so they can
be read while the shop is broken. A record is written before its change is made, and
taken back if the change fails.
"""

import argparse
import copy
import difflib
import json
import re
import secrets
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints
from shop_words import revealing_words

from kubectl import Kubectl, LabError, Object, as_list

SHOP = "shop"
CHANGES = "changes"
FLAGS = "feature-flags"
FLAGS_FILE = "flags.json"
IMAGE = "registry.shop.internal/shop"
MAX_DIFF = 4000
MAX_VALUE = 256
MAX_REPLICAS = 5

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
SETTING = re.compile(r"SHOP_[A-Z][A-Z0-9_]{0,60}")
SENSITIVE = r"[A-Za-z_]*(?:PASSWORD|SECRET|TOKEN|CREDENTIAL|DATABASE_URL)"
USER_INFO = re.compile(r"(?<=://)[^/@\s]+@")
# A name such as SHOP_API_TOKEN, followed by its value on the next line.
SENSITIVE_PAIR = re.compile(rf"(name: {SENSITIVE}\n[ +-]*value: )[^\n]+", re.IGNORECASE)
SENSITIVE_KEY = re.compile(rf"(?m)^([ +-]*{SENSITIVE}: )[^\n]+$", re.IGNORECASE)
# Kubernetes adds these, and they say nothing about the change.
NOISE = (
    "creationTimestamp", "generation", "managedFields", "resourceVersion", "uid",
)  # fmt: skip


class ChangeError(LabError):
    """The change was refused. The message never repeats a value."""


class Kind(StrEnum):
    DEPLOY = "deploy"
    CONFIG = "config"
    FLAG = "flag"


class Role(StrEnum):
    """Who asked for the change. A role, never a person's name."""

    CI = "ci"
    DEVELOPER = "developer"
    OPERATOR = "operator"


type Text = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, StringConstraints(pattern=r"^chg_[a-z0-9]{1,32}$")]
    time: AwareDatetime
    kind: Kind
    target: Text
    actor_role: Role
    summary: Text
    diff: Annotated[str, StringConstraints(max_length=MAX_DIFF)]


class Dumper(yaml.SafeDumper):
    """Writes text with several lines as such, so a diff of it can be read."""


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style)


Dumper.add_representer(str, _text)


def masked(text: str) -> str:
    """Replace whatever could be a password. It is a second line of defence."""
    text = USER_INFO.sub("***@", text)
    text = SENSITIVE_PAIR.sub(r"\1'***'", text)
    return SENSITIVE_KEY.sub(r"\1'***'", text)


def described(item: Object | None) -> list[str]:
    """Return an object as lines of YAML, without noise and without secrets."""
    if item is None:
        return []
    kept = {key: value for key, value in item.items() if key != "status"}
    metadata = {k: v for k, v in item["metadata"].items() if k not in NOISE}
    notes = {
        key: value
        for key, value in metadata.pop("annotations", {}).items()
        if key != "deployment.kubernetes.io/revision"
    }
    if notes:
        metadata["annotations"] = notes
    dumped: str = yaml.dump({**kept, "metadata": metadata}, Dumper=Dumper, width=10_000)
    return masked(dumped).splitlines()


def difference(old: Object | None, new: Object) -> str:
    lines = list(difflib.unified_diff(described(old), described(new), n=2, lineterm=""))
    text = "\n".join(lines[2:])  # The first two lines only name the files.
    if len(text) <= MAX_DIFF:
        return text
    kept = text[: MAX_DIFF - 40]
    return f"{kept}\n[{len(text) - len(kept)} more characters]"


def container(item: Object) -> Object:
    found: Object = item["spec"]["template"]["spec"]["containers"][0]
    return found


def set_variable(item: Object, name: str, value: str) -> None:
    variables = container(item)["env"]
    for entry in variables:
        if entry["name"] == name:
            if "valueFrom" in entry:
                raise ChangeError(f"{name} comes from a Secret or from the pod")
            entry["value"] = value
            return
    variables.append({"name": name, "value": value})


def check_setting(name: str, value: str) -> None:
    if not SETTING.fullmatch(name) or name == "SHOP_VERSION":
        raise ChangeError(f"{name!r} is not a setting that can be changed")
    if re.fullmatch(SENSITIVE, name) or USER_INFO.search(value):
        raise ChangeError(f"{name} holds a secret, so it can't be changed here")
    if len(value) > MAX_VALUE or not value.isprintable():
        raise ChangeError(f"the value of {name} is too long or not printable")


@dataclass
class ChangeLog:
    kubectl: Kubectl
    role: Role
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    def deploy(self, service: str, version: str) -> Change:
        if not VERSION.fullmatch(version):
            raise ChangeError("a version looks like 1.2.3")
        old = self.service(service)
        new = copy.deepcopy(old)
        before = container(new)["image"].rpartition(":")[2]
        container(new)["image"] = f"{IMAGE}:{version}"
        set_variable(new, "SHOP_VERSION", version)
        summary = f"Deploy {service} {version}, which replaces {before}."
        return self._replace(Kind.DEPLOY, service, summary, old, new)

    def scale(self, component: str, replicas: int) -> Change:
        most = 1 if component in ("notifier", "postgres", "redis") else MAX_REPLICAS
        if not 0 <= replicas <= most:
            raise ChangeError(f"{component} can have 0 to {most} replicas")
        old = self.deployment(component)
        new = copy.deepcopy(old)
        before, new["spec"]["replicas"] = new["spec"]["replicas"], replicas
        summary = f"Scale {component} from {before} to {replicas} replicas."
        return self._replace(Kind.CONFIG, component, summary, old, new)

    def config(self, service: str, values: Mapping[str, str]) -> Change:
        for name, value in values.items():
            check_setting(name, value)
        old = self.service(service)
        new = copy.deepcopy(old)
        for name, value in values.items():
            set_variable(new, name, value)
        summary = f"Set {', '.join(sorted(values))} for {service}."
        return self._replace(Kind.CONFIG, service, summary, old, new)

    def flag(self, name: str, value: bool) -> Change:
        old = self.kubectl.find("configmap", FLAGS, SHOP)
        if old is None:
            raise ChangeError("the shop has no feature flags")
        flags = json.loads(old["data"][FLAGS_FILE])
        if name not in flags:
            raise ChangeError(f"there is no such flag. There is: {', '.join(flags)}")
        new = copy.deepcopy(old)
        new["data"][FLAGS_FILE] = json.dumps({**flags, name: value}) + "\n"
        summary = f"Turn {name} {'on' if value else 'off'}."
        return self._replace(Kind.FLAG, name, summary, old, new)

    def install(self, objects: Sequence[Object]) -> list[Change]:
        """Create or update objects from the manifests. Skip those that are current."""
        for item in objects:
            if item["kind"] == "Secret":
                raise ChangeError("a Secret is never recorded, so it can't go here")
        found = self.kubectl.find_all(objects)
        made: list[Change] = []
        changed: list[Object] = []
        for item, old in zip(objects, found, strict=True):
            # The API fills in many fields, so an update is compared after that.
            new = item if old is None else self.kubectl.preview(item)
            if described(old) == described(new):
                continue
            made.append(self._describe(item, old, new))
            changed.append(item)
        if changed:
            self._save(made, lambda: self.kubectl.apply(changed))
        return made

    def read(self) -> list[Change]:
        """Return every record, the oldest first."""
        answer = self.kubectl.get("configmap", f"--namespace={CHANGES}")
        records = [
            Change.model_validate_json(item["data"]["record.json"])
            for item in answer["items"]
            if item["metadata"]["name"].startswith("chg-")
        ]
        return sorted(records, key=lambda change: (change.time, change.id))

    def deployment(self, name: str) -> Object:
        found = self.kubectl.find("deployment", name, SHOP)
        if found is None:
            raise ChangeError(f"the shop has no component {name!r}")
        return found

    def service(self, name: str) -> Object:
        found = self.deployment(name)
        if not container(found)["image"].startswith(f"{IMAGE}:"):
            raise ChangeError(f"{name} is not one of the shop's own services")
        return found

    def _describe(self, item: Object, old: Object | None, new: Object) -> Change:
        name, kind = item["metadata"]["name"], item["kind"]
        if old is not None:
            summary = f"Update {kind} {name}."
        elif kind == "Deployment":
            version = container(item)["image"].partition("@")[0].rpartition(":")[2]
            summary = f"Install {name} {version}."
        else:
            summary = f"Add {kind} {name}."
        category = Kind.DEPLOY if kind in ("Deployment", "Job") else Kind.CONFIG
        return self._change(category, name, summary, difference(old, new))

    def _replace(
        self, kind: Kind, target: str, summary: str, old: Object, new: Object
    ) -> Change:
        if old == new:
            raise ChangeError(f"{target} is already set up like that")
        change = self._change(kind, target, summary, difference(old, new))
        # The object still has its version number, so the API refuses this if anybody
        # else changed it in the meantime.
        self._save(
            [change],
            lambda: self.kubectl.run("replace", "--filename=-", stdin=json.dumps(new)),
        )
        return change

    def _change(self, kind: Kind, target: str, summary: str, diff: str) -> Change:
        if words := revealing_words(f"{target}\n{summary}\n{diff}"):
            raise ChangeError(f"the change holds a word that may not appear: {words}")
        return Change(
            id=f"chg_{secrets.token_hex(5)}",
            time=self.now(),
            kind=kind,
            target=target,
            actor_role=self.role,
            summary=summary,
            diff=diff,
        )

    def _save(self, changes: Sequence[Change], make: Callable[[], object]) -> None:
        records: list[Object] = [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": record_name(change), "namespace": CHANGES},
                "immutable": True,
                "data": {"record.json": change.model_dump_json(indent=2)},
            }
            for change in changes
        ]
        self.kubectl.run("create", "--filename=-", stdin=json.dumps(as_list(records)))
        try:
            make()
        except LabError:
            for change in changes:
                self.kubectl.run(
                    "delete", "configmap", record_name(change), f"--namespace={CHANGES}"
                )
            raise


def record_name(change: Change) -> str:
    # Kubernetes allows no underscore in a name.
    return change.id.replace("_", "-")


def assignment(text: str) -> tuple[str, str]:
    name, found, value = text.partition("=")
    if not found:
        raise argparse.ArgumentTypeError("write NAME=VALUE")
    return name, value


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(prog="changes.py", description=__doc__)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--role", type=Role, choices=list(Role), default=Role.OPERATOR)
    commands = main.add_subparsers(dest="command", required=True)
    deploy = commands.add_parser("deploy", parents=[shared])
    deploy.add_argument("service")
    deploy.add_argument("version")
    scale = commands.add_parser("scale", parents=[shared])
    scale.add_argument("component")
    scale.add_argument("replicas", type=int)
    config = commands.add_parser("config", parents=[shared])
    config.add_argument("service")
    config.add_argument("values", type=assignment, nargs="+", metavar="NAME=VALUE")
    flag = commands.add_parser("flag", parents=[shared])
    flag.add_argument("name")
    flag.add_argument("value", choices=("on", "off"))
    commands.add_parser("list", parents=[shared])
    return main


def run(arguments: argparse.Namespace, log: ChangeLog) -> list[Change]:
    match arguments.command:
        case "deploy":
            return [log.deploy(arguments.service, arguments.version)]
        case "scale":
            return [log.scale(arguments.component, arguments.replicas)]
        case "config":
            return [log.config(arguments.service, dict(arguments.values))]
        case "flag":
            return [log.flag(arguments.name, arguments.value == "on")]
        case _:
            return log.read()


def main() -> None:
    arguments = parser().parse_args()
    try:
        for change in run(arguments, ChangeLog(Kubectl(), arguments.role)):
            time = change.time.strftime("%H:%M:%S")
            print(f"{change.id}  {time}  {change.kind:<6}  {change.summary}")
    except LabError as error:
        sys.exit(f"changes: {error}")


if __name__ == "__main__":
    main()
