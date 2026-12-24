"""Runs the lab's own kubectl against the lab's own cluster, and nothing else.

`make lab-up` copies kubectl out of the node image, so its version always matches and it
is covered by that image's digest. The kubeconfig stays inside the repository.
"""

import http.client
import json
import re
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
MANIFESTS = Path(__file__).resolve().parent / "manifests"
STATE = ROOT / ".cache" / "lab"
FORWARDING = re.compile(r"Forwarding from 127\.0\.0\.1:(\d+) ->")

type Object = dict[str, Any]


class LabError(RuntimeError):
    """Something in the lab didn't work. The message is safe to print."""


@dataclass(frozen=True)
class Kubectl:
    program: Path = ROOT / ".tools" / "bin" / "kubectl"
    kubeconfig: Path = STATE / "kubeconfig"

    def command(self, *arguments: str) -> list[str]:
        if not self.kubeconfig.is_file():
            raise LabError("the lab isn't running. Start it with 'make lab-up'")
        return [str(self.program), f"--kubeconfig={self.kubeconfig}", *arguments]

    def run(
        self, *arguments: str, stdin: str | None = None, timeout: float = 60
    ) -> str:
        """Return the output. A failure names the arguments, but never the input."""
        what = " ".join(["kubectl", *arguments])
        try:
            result = subprocess.run(  # noqa: S603  (fixed program, no shell)
                self.command(*arguments),
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise LabError(f"{what}: no answer within {timeout:g} s") from None
        if result.returncode != 0:
            raise LabError(f"{what}: {result.stderr.strip()[-1500:]}")
        return result.stdout

    def get(self, *arguments: str) -> Object:
        found: Object = json.loads(self.run("get", *arguments, "--output=json"))
        return found

    def find(self, kind: str, name: str, namespace: str) -> Object | None:
        """Return one object, or None if it doesn't exist."""
        text = self.run(
            "get", kind, name, f"--namespace={namespace}",
            "--ignore-not-found", "--output=json",
        )  # fmt: skip
        found: Object | None = json.loads(text) if text.strip() else None
        return found

    def render(self, folder: str) -> list[Object]:
        """Build one folder of manifests. roles.sql comes from outside of it."""
        text = self.run(
            "kustomize", "--load-restrictor=LoadRestrictionsNone",
            str(MANIFESTS / folder),
        )  # fmt: skip
        return [item for item in yaml.safe_load_all(text) if item]

    def apply(self, objects: Sequence[Object]) -> None:
        self.run(
            "apply", "--server-side", "--force-conflicts", "--field-manager=lab",
            "--filename=-", stdin=json.dumps(as_list(objects)),
        )  # fmt: skip

    def find_all(self, objects: Sequence[Object]) -> list[Object | None]:
        """Look for each object in the cluster. Absent ones are None."""
        text = self.run(
            "get", "--filename=-", "--ignore-not-found", "--output=json",
            stdin=json.dumps(as_list(objects)),
        )  # fmt: skip
        answer = json.loads(text) if text.strip() else {"items": []}
        # For one object, kubectl leaves the list out.
        there = {identity(item): item for item in answer.get("items", [answer])}
        return [there.get(identity(item)) for item in objects]

    def preview(self, item: Object) -> Object:
        """Return what the object would be after `apply`, without changing it."""
        found: Object = json.loads(
            self.run(
                "apply", "--server-side", "--force-conflicts", "--field-manager=lab",
                "--dry-run=server", "--output=json", "--filename=-",
                stdin=json.dumps(item),
            )
        )  # fmt: skip
        return found

    @contextmanager
    def forward(self, namespace: str, name: str, port: int) -> Iterator[HttpClient]:
        """Open a local port to a Service. This also works past network policies."""
        process = subprocess.Popen(  # noqa: S603  (fixed program, no shell)
            self.command(
                "port-forward", f"--namespace={namespace}", "--address=127.0.0.1",
                f"service/{name}", f":{port}",
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )  # fmt: skip
        try:
            assert process.stdout is not None and process.stderr is not None  # noqa: S101
            line = process.stdout.readline()
            match = FORWARDING.search(line)
            if not match:
                process.kill()
                raise LabError(
                    f"no connection to {namespace}/{name}:"
                    f" {process.stderr.read().strip()[-500:]}"
                )
            yield HttpClient(int(match[1]))
        finally:
            process.terminate()
            process.wait()


def identity(item: Object) -> tuple[str, str, str]:
    metadata = item["metadata"]
    return item["kind"], metadata.get("namespace", ""), metadata["name"]


def as_list(objects: Sequence[Object]) -> Object:
    return {"apiVersion": "v1", "kind": "List", "items": list(objects)}


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes

    def json(self) -> Any:  # noqa: ANN401  (JSON can be anything)
        return json.loads(self.body)


@dataclass(frozen=True)
class HttpClient:
    """Plain HTTP to a forwarded port. It ignores any proxy settings."""

    port: int

    def request(
        self,
        method: str,
        path: str,
        body: object = None,
        headers: Mapping[str, str] | None = None,
    ) -> Answer:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(
                method,
                path,
                json.dumps(body) if body is not None else None,
                {"Content-Type": "application/json", **(headers or {})},
            )
            response = connection.getresponse()
            return Answer(response.status, response.read())
        except (OSError, http.client.HTTPException) as error:
            raise LabError(f"{method} {path}: {type(error).__name__}") from None
        finally:
            connection.close()

    def get(self, path: str, **query: str | int) -> Any:  # noqa: ANN401
        """Return the JSON of a successful answer."""
        address = f"{path}?{urlencode(query)}" if query else path
        answer = self.request("GET", address)
        if answer.status != 200:
            raise LabError(f"GET {address}: {answer.status} {answer.body[:300]!r}")
        return answer.json()
